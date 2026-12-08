"""Manage the private group from the server filesystem; plaintext invite codes are issued once."""

import argparse
import json
import os
from pathlib import Path

from access import issue, revoke
from store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data",
        type=Path,
        default=Path(os.environ.get("RNIMU_DATA", Path(__file__).parent / "var")),
    )
    sub = parser.add_subparsers(dest="operation", required=True)
    invite = sub.add_parser("invite")
    invite.add_argument("--label", default="")
    invite.add_argument("--member")
    invite.add_argument("--days", type=int, default=7)
    invite.add_argument("--role", choices=["member", "curator"], default="member")
    invite.add_argument(
        "--output", type=Path, required=True, help="New private file for the one-time invitation"
    )
    sub.add_parser("list")
    drop = sub.add_parser("revoke")
    drop.add_argument("kind", choices=["invite", "member", "session"])
    drop.add_argument("id")
    sub.add_parser("retry-jobs")
    args = parser.parse_args()
    store = Store(args.data)
    if args.operation == "invite":
        # Preflight private destination and use O_EXCL so a used operational copy is never overwritten.
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                invitation = issue(store, args.label, args.days, args.member, args.role)
                f.write(invitation.pop("token") + "\n")
        except BaseException:
            args.output.unlink(missing_ok=True)
            raise
        print(json.dumps(invitation))
        return
    if args.operation == "revoke":
        if not revoke(store, args.kind, args.id):
            raise SystemExit("Запись не найдена.")
        print("Доступ отозван.")
        return
    with store.db() as conn:
        if args.operation == "retry-jobs":
            n = conn.execute(
                "UPDATE jobs SET status='pending',detail='' WHERE status='failed'"
            ).rowcount
            print(f"Повторно поставлено в очередь: {n}")
            return
        for table, cols in [
            ("members", "id,label,role,created,revoked"),
            ("invitations", "id,member_id,created,expires,claimed,revoked"),
            ("sessions", "id,member_id,created,expires,revoked"),
        ]:
            print(
                table,
                json.dumps(
                    [dict(r) for r in conn.execute(f"SELECT {cols} FROM {table}")],
                    ensure_ascii=False,
                ),
            )


if __name__ == "__main__":
    main()
