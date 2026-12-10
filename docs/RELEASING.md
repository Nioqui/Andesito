# Releasing Andesito

Andesito ships on PyPI as `andesito`. Users install it with `install.ps1` (uv) or `uv tool install "andesito[tray]"`.
Versions follow [Semantic Versioning](https://semver.org/): while it is `0.x`, a minor bump may change behavior.

## Checklist

1. **Tests pass**: `.\.venv\Scripts\python.exe -m unittest discover -s tests`
2. **Version**: bump `version` in `pyproject.toml`, and add the release to `CHANGELOG.md`.
3. **Build** into a folder outside the repo:
   `uv build --out-dir <tmp>\dist`
4. **Check the metadata**: `uvx twine check <tmp>\dist\*` must print `PASSED` for both files.
5. **Check the contents**: the wheel holds only `andesito/` and its metadata; the sdist holds the code, the tests,
   `README.md` and `pyproject.toml`. No logs, outputs, workflows or local paths.
6. **Try the installer on the wheel**, isolated from your own setup:

   ```powershell
   $env:UV_TOOL_DIR = "<tmp>\tools"; $env:UV_TOOL_BIN_DIR = "<tmp>\bin"
   $env:UV_PYTHON_INSTALL_DIR = "<tmp>\python"; $env:UV_PYTHON_PREFERENCE = "only-managed"
   $env:UV_NO_MODIFY_PATH = "1"; $env:ANDESITO_HOME = "<tmp>\home"
   $env:ANDESITO_INSTALL_SOURCE = (Get-ChildItem <tmp>\dist\*.whl).FullName
   Get-Content -Raw .\install.ps1 | Invoke-Expression
   andesito --version; andesito doctor
   ```

   `only-managed` makes uv download its own Python, as on a machine without one.
7. **Commit and tag**: `git tag v<version>`, then push the commit and the tag.
8. **Publish**: `uv publish <tmp>\dist\*` with a PyPI API token (`UV_PUBLISH_TOKEN`), scoped to the `andesito`
   project after the first upload.
9. **Verify from PyPI** in a clean, isolated folder: repeat step 6 without `ANDESITO_INSTALL_SOURCE`.
10. **GitHub release** for the tag, with the `CHANGELOG.md` entry as its notes.

A version can never be uploaded to PyPI twice: if something is wrong after step 8, fix it and release the next
patch version.
