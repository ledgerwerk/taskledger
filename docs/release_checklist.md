# Release checklist

Build Taskledger from the intended release tag or commit in a clean environment.
Set `VERSION` to the package version without the Git tag prefix. Before publishing,
verify that the artifact version agrees across package metadata, the imported
module, and CLI output.

```bash
: "${VERSION:?Set VERSION to the intended package version}"
python -m build
python -m twine check dist/*
python -m pip install --force-reinstall "dist/taskledger-${VERSION}-"*.whl

test "$(taskledger --version)" = "taskledger ${VERSION}"
test "$(python -c 'import taskledger; print(taskledger.__version__)')" = "${VERSION}"
test "$(python -c 'from importlib.metadata import version; print(version("taskledger"))')" = "${VERSION}"
```

Use Python 3.11+ and the dependency bounds declared in `pyproject.toml`: Ledgercore
`>=0.6.2,<0.7.0`, Typer `>=0.19.2`, and Click `>=8.2.0`. Ledgercore 0.6.2
is the first tested release providing `ledgercore.uuids`, used for UUIDv7 IDs. The CLI
uses `Literal` and PEP 604 parameter annotations that require the Typer floor. The CLI
contract suite uses Click's separate stderr capture, so Click 8.2.0 is its minimum.
Confirm that the wheel contains `taskledger/py.typed` and required runtime package
files. Run the full test, lint, type, Sphinx, Documentledger, and SpecMason gates
before finalizing the release or publishing artifacts. Keep planned releases undated;
set a release date only when finalizing an authorized release.
