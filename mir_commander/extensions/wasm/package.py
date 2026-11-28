from pathlib import Path

# The WASM module is the only code of a package.
_FORBIDDEN_SUFFIXES = {".so", ".dylib", ".dll", ".pyd", ".py", ".pyc"}


def check_files(root: Path) -> list[str]:
    """Static checks of the files of an extension package; returns the found problems."""
    errors = []
    for path in root.rglob("*"):
        if path.suffix in _FORBIDDEN_SUFFIXES:
            errors.append(f"Forbidden file {path.relative_to(root)}")
        elif not path.resolve().is_relative_to(root):
            errors.append(f"{path.relative_to(root)} points outside the package")
    return errors
