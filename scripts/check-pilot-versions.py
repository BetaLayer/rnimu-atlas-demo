"""Smoke-check the installed runtime against the Codespaces release pins."""
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def main():
    pins = Path(__file__).with_name("pilot-constraints.txt")
    errors = []
    count = 0
    for line in pins.read_text(encoding="utf-8").splitlines():
        specification = line.split("#", 1)[0].strip()
        if not specification:
            continue
        name, expected = specification.split("==")
        count += 1
        try:
            installed = version(name)
        except PackageNotFoundError:
            installed = "не установлен"
        if installed != expected:
            errors.append(f"{name}: ожидается {expected}, найдено {installed}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Проверено версий библиотек: {count}.")


if __name__ == "__main__":
    main()
