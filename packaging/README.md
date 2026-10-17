`Build-Buddy.ps1` builds the application and current-user Windows setup.
The release version comes from `buddy/__init__.py`; `scripts/build_metadata.py`
generates the application EXE version resource and `version.json` provenance.

The build fetches the official **Ollama 0.40.0 Windows x64 CPU/NVIDIA ZIP**
through `scripts/fetch_ollama_runtime.py`. Its pinned GitHub release SHA256 is
verified before extraction, archive paths are constrained to the workspace,
and the upstream license and provenance are included. The 1.37 GiB archive
expands to about 1.81 GiB; model weights are excluded. The application uses
its own `runtime/ollama/ollama.exe`, loopback port `11435`, and model storage
under `%LOCALAPPDATA%/BuddyMVP/models/ollama`. It creates a Windows Job Object
for its server and workers and closes that owned process tree on exit.

The normal build produces `dist/Buddy-<version>-Windows-Setup.exe` and an
adjacent release JSON containing application and installer SHA256 hashes.
Use `-SkipInstaller` for a portable-folder-only development build, or
`-SkipDependencyInstall` when the build environment is already prepared.

`Get-InnoCompiler.ps1` downloads **Inno Setup 6.7.3** from its official immutable
GitHub release. It verifies the pinned SHA256 and valid **Pyrsys B.V.** Windows
Authenticode signature before running the upstream installer's portable mode.
The compiler remains under `.cache/build-tools/inno-6.7.3`; it adds no machine
installation, PATH entry, shortcut, file association, or uninstall entry.
Cache reuse checks the extracted compiler files against their saved hashes.

`Buddy.iss` installs to `%LOCALAPPDATA%/Programs/Buddy` with no administrator
request, a Start menu shortcut, an optional desktop shortcut, and a Windows
uninstall entry. The complete `dist/Buddy` directory is included, including its
managed local runtime. Uninstall removes installed application files and leaves
separately stored user settings and downloaded models intact. Launch after
installation is optional and unchecked; silent installation never launches Buddy.

Compiler invocation:

```powershell
$buddyCompiler = & .\packaging\Get-InnoCompiler.ps1
$buddyVersion = & .\.venv\Scripts\python.exe .\scripts\build_metadata.py --version
& $buddyCompiler "/DBuddyVersion=$buddyVersion" "/DBuddySourceDir=$PWD\dist\Buddy" "/DBuddyOutputDir=$PWD\dist" .\packaging\Buddy.iss
```

Repeatable metadata checks (the build environment already includes PyInstaller):

```powershell
& .\.venv\Scripts\python.exe .\packaging\test_metadata.py
```

Official upstream references:

- [Download verification](https://jrsoftware.org/isdl-verify.php)
- [Pinned 6.7.3 release](https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3)
- [Portable-mode implementation](https://github.com/jrsoftware/issrc/blob/is-6_7_3/isportable.iss)
- [Current-user installation behavior](https://jrsoftware.org/ishelp/topic_setup_privilegesrequired.htm)
