"""Strict hourly Forma export of the public baseline plus reviewed, licensed Zenodo PLYs.

The curated catalog contains record (version-specific integer ID), file, sha256, license,
level, reference (public survey citation), and a survey in reconstruction.register_ply format.
The upstream record must be open and must identify the exact PLY, its license, authors and hash.
Surveys are reviewed on main and include independently held-out control vertices in campus metres.
"""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.parse import quote, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

import numpy as np
from reconstruction import hourly
from reconstruction.register_ply import read_cloud, register
from store import Store


LICENSES = {
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
}
ALLOWED_LEVELS = {"outside", "1", "2", "3", "4"}
MAX_PLY = 64 * 1024**2
FORMA_SHA256 = "f746dc80c35120c52539c4c85950b7e877a770a447d2eabd75e1937aa2159e31"


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Unexpected redirect from the public record host")


def fetch(url, limit):
    # All request URLs are constructed below from an integer and a checked base name.
    accept = "application/octet-stream" if url.endswith("/content") else "application/vnd.inveniordm.v1+json"
    request = Request(url, headers={"User-Agent": "PirogovCraft-Public-Model/1.0", "Accept": accept})
    with build_opener(NoRedirects()).open(request, timeout=30) as reply:
        body = reply.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Public source exceeds size limit")
    return body


def sha(data):
    return hashlib.sha256(data).hexdigest()


def text_field(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 500 and value.isprintable()


def public_record(item, fetch_bytes):
    number = item["record"]
    filename = item["file"]
    if (type(number) is not int or number < 1 or number > 10**12
            or not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,148}\.ply", filename)
            or not re.fullmatch("[0-9a-f]{64}", item["sha256"]) or item["license"] not in LICENSES):
        raise ValueError("Invalid version, point file, license or SHA pin")
    if item["level"] not in ALLOWED_LEVELS or item["survey"].get("ply_sha256") != item["sha256"]:
        raise ValueError("Survey must be bound to the exact public PLY and an atlas level")
    reference = urlsplit(item["reference"])
    if (reference.scheme != "https" or not reference.hostname or reference.username or reference.password
            or reference.query or reference.fragment or not text_field(item["reference"])):
        raise ValueError("Provide a public, credential-free reference for the metric controls")
    api = f"https://zenodo.org/api/records/{number}"
    record = json.loads(fetch_bytes(api, 4 * 1024**2))
    access = record.get("access", {})
    if (str(record.get("id")) != str(number) or not record.get("is_published") is True
            or access.get("record") != "public" or access.get("files") != "public" or access.get("status") != "open"):
        raise ValueError("The exact upstream record and its files must be published and open")
    metadata = record["metadata"]
    licenses = [r["id"].lower() for r in metadata["rights"]]
    if licenses != [item["license"].lower()]:
        raise ValueError("Upstream record does not grant the curated public license")
    authors = [c["person_or_org"]["name"] for c in metadata["creators"]]
    title = metadata["title"]
    if not authors or not all(text_field(t) for t in [*authors, title]):
        raise ValueError("Upstream attribution missing")
    entry = record["files"]["entries"].get(filename)
    if not entry or entry["key"] != filename or type(entry["size"]) is not int or not 1 <= entry["size"] <= MAX_PLY:
        raise ValueError("The pinned point file is absent or larger than 64 MiB")
    payload = fetch_bytes(api + "/files/" + quote(filename, safe="") + "/content", entry["size"])
    if len(payload) != entry["size"] or sha(payload) != item["sha256"]:
        raise ValueError("Public point file does not match the reviewed SHA-256 pin")
    kind, checksum = entry["checksum"].split(":", 1)
    if kind not in ("md5", "sha256") or hashlib.new(kind, payload, usedforsecurity=False).hexdigest() != checksum:
        raise ValueError("Upstream file checksum does not match the downloaded PLY")
    credit = {"record": number, "url": f"https://zenodo.org/records/{number}", "file": filename,
              "title": title, "authors": authors, "license": item["license"], "license_url": LICENSES[item["license"]],
              "sha256": item["sha256"], "level": item["level"], "reference": item["reference"]}
    return payload, credit


def registered(path, survey):
    xyz, rgb = read_cloud(path)
    positions, audit = register(xyz, survey)
    low, high = np.array(audit["control_bounds_xyz_m"])
    margin = min(5.0, max(1.0, 0.3 * np.linalg.norm(high - low)))
    supported = np.all((positions >= low-margin) & (positions <= high+margin), axis=1)
    if supported.sum() < 12:
        raise ValueError("Too few points within reach of the metric controls")
    return positions[supported], rgb[supported]


def build(catalog, baseline, forma, output, fetch_bytes=fetch):
    if output.exists():
        raise ValueError("Choose a new output directory")
    if sha(forma.read_bytes()) != FORMA_SHA256:
        raise ValueError("Unexpected Forma executable")
    config = json.loads(catalog.read_bytes())
    if config.get("schema") != 1 or not isinstance(config.get("sources"), list) or len(config["sources"]) > 32:
        raise ValueError("Expected a version 1 catalog with up to 32 sources")
    groups, credits, excluded, seen = defaultdict(list), [], [], set()
    output.parent.mkdir(parents=True, exist_ok=True)
    master = baseline.read_bytes()
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        job = Path(temp)
        for item in config["sources"]:
            raw, credit = public_record(item, fetch_bytes)
            if credit["sha256"] in seen:
                raise ValueError("A point file can occur only once in the catalog")
            seen.add(credit["sha256"])
            path = job / "points.ply"
            path.write_bytes(raw)
            try:
                positions, rgb = registered(path, item["survey"])
            except (ValueError, KeyError, TypeError, IndexError, np.linalg.LinAlgError) as error:
                excluded.append({"record": item["record"], "file": item["file"], "reason": str(error)})
                continue
            groups[item["level"]].append((positions, rgb))
            credits.append(credit)
        layer, addition, cell, count = hourly.make_layer(groups)
        scene = job / "public.forma"
        scene.write_bytes(master + (b"\n" + addition.encode() if addition else b""))
        # There is no student Store in this mode. The shared hourly runner strictly exports
        # the assembled public scene into a fresh throwaway Store on every Action run.
        store = Store(job / "isolated")
        hourly.build_model(store, scene, forma.resolve())
        _, release = hourly.load_current(store)
        package = job / "artifact"
        package.mkdir()
        shutil.copyfile(release / "campus.glb", package / "campus.glb")
        layer_bytes = hourly.encoded(layer)
        (package / "layer.json").write_bytes(layer_bytes)
        model_hash = sha(scene.read_bytes())
        report = {"schema": 1, "mode":"public-curated-only", "status":"ready" if count else "baseline",
                  "source_count":len(credits), "voxel_count":count, "voxel_m":cell,
                  "point_count":sum(len(p) for chunks in groups.values() for p,_ in chunks),
                  "levels":sorted(groups), "catalog_sha256":sha(hourly.encoded(config)), "baseline_sha256":sha(master),
                  "geometry_sha256":model_hash, "layer_sha256":sha(layer_bytes),
                  "glb_sha256":sha((package / "campus.glb").read_bytes()),
                  "sources":credits, "excluded":excluded}
        report["version"] = sha(hourly.encoded(report))
        (package / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        base_credit = baseline.with_name("ATTRIBUTION.txt")
        lines = [base_credit.read_text().rstrip(), ""] if base_credit.is_file() else []
        lines += ["Public model layer — metric registration, cropping and voxelisation of the following point files."]
        for source in credits:
            lines += ["", source["title"], ", ".join(source["authors"]), source["file"], source["url"],
                      source["license"] + " " + source["license_url"]]
        if not credits:
            lines.append("No registered public point sources. The artifact contains the baseline.")
        (package / "ATTRIBUTION.txt").write_text("\n".join(lines)+"\n")
        package.rename(output)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.root
    report = build(root/"scripts/public-model-sources.json", root/"model/rnimu.forma",
                   root/"forma/forma", args.output)
    print(json.dumps({key:report[key] for key in ("mode","status","source_count","point_count","voxel_count","version")}))
    if report["excluded"]:
        print(f'{len(report["excluded"])} public point file(s) failed geometric registration; see report.json.', file=sys.stderr)


if __name__ == "__main__":
    main()
