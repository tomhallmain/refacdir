# refacdir

RefacDir runs scripted file management from YAML configs: renaming, moving, deduplicating, backing up and more. Run it from a desktop UI, the command line or another application.

## Getting started

1. Copy `examples/config_example.yaml` into your user configs directory under a new name.
2. Edit it to set up your file management actions.
3. Start the UI with `python app.py`, or run the actions directly with `python run.py`.

Each config file becomes one batch job. Jobs run in order of config file name, and the actions in a file run in the order they are listed. `python run.py --help` lists the command line options.

## Actions

- **Duplicate removal**
- **File renaming and moving**, with the functions `move_files`, `rename_by_ctime`, `rename_by_mtime` and `rename_by_name_hash` (a shorter name ending in a hash of the original one)
- **Directory flattening**: take all files in recursive directories and flatten them into the base directory
- **Archive extraction**: unpack ZIP files matching a name pattern and merge their contents into one directory
- **Trash removal**: empty chosen directories, and optionally the system trash
- **Backups**, with the modes `PUSH_AND_REMOVE`, `PUSH`, `PUSH_DUPLICATES`, `MIRROR` and `MIRROR_DUPLICATES`, or `FILES_AND_DIRS` or `DIRS_ONLY` (both exclusive of the other modes)
- **Directory observation**: report counts of file types
- **Image categorization** using CLIP (requires [Weidr](https://github.com/tomhallmain/Weidr))

To let renamer and trash removal mappings skip missing directories instead of failing, enable "Run actions even if some directories are missing" under Operation Settings, or pass `--skip-missing-locations`.

## Filename patterns and file types

- **Named definitions:** define filename functions and sets of file types under `filename_mapping_functions` and `filetype_definitions` in the config YAML, then reference them by name elsewhere in the config.
- **Inline patterns:** the built-in `REP`, `DIGITS`, `HEX` and `ALNUM` primitives need no named definition. Write `{{type:arg1:arg2}}` directly in a pattern:
  - `{{digits:4}}`: four digits
  - `{{hex:64}}`: 64 uppercase hex characters
  - `{{alnum:8:true:_}}`: 8 lowercase alphanumeric characters plus underscore
- **Python functions:** for custom search logic, define functions in `custom_file_name_search_funcs.py` in your user configs directory and reference them by name in the config YAML. The file is created from a template on first use, and edits apply on the next run.

## User interface

- **Replace Paths** changes or removes a directory path in all config files at once, and lists referenced directories that no longer exist.
- **Idle shutdown** closes the UI after a period without keyboard or mouse activity. The default is 30 minutes; change it in the sidebar.

### Drafting actions with a language model

Click "Draft with AI..." in an action's dialog and describe what you want in plain language. The model drafts a complete action, which you can review and preview before applying it.

To choose the model server, click "LLM Settings..." in the config editor or in the draft dialog. Supported servers:

- **Ollama** (the default, at `http://127.0.0.1:11434`)
- **OpenAI-compatible servers**, such as Basalt, llama.cpp, LM Studio and vLLM
- **Anthropic** (paid)

**Privacy:** if the server is on another machine, your descriptions are sent there, including any paths in them. The API key is stored encrypted and sent only to the server it was entered for.

**Troubleshooting:** the settings are stored as `llm_*` keys in `config.json`; restart the app after editing that file by hand. Two of them help when drafts go wrong:

- `llm_context_length` (Ollama only): raise it if responses are cut off. It is also in the settings dialog, as the context size.
- `llm_track_prompts_and_responses`: set it to `true` to record prompts and responses in the cache directory. The recording is not encrypted.

## Where your data is stored

User configs, caches and logs live outside the repo, in `configs`, `cache` and `logs` under a per-user app data directory:

- Windows: `%LOCALAPPDATA%\refacdir\`
- Linux and macOS: `~/.local/share/refacdir/`

Configs and cache files left in the repo by older versions are moved there automatically on first start.

### Encryption keys

The cache is encrypted. Its keys are in `MyPersonalApplicationsService/RefacDir__key_store.json`, under:

- Windows: `%LOCALAPPDATA%`
- macOS: `~/Library/Application Support`
- Linux: `$XDG_DATA_HOME` (default `~/.local/share`)

Only the passphrase protecting the keys stays in the OS keychain. Keys that older versions kept in the keychain are moved into the file on first start.

After every write, the key store is backed up to an external drive; set `REFACDIR_KEY_BACKUP_DIR` to choose where. To check the state of that backup, run `python scripts/key_material.py`. To take one by hand, run `python scripts/key_material.py backup`.

## Server

While the UI is running, other applications can trigger runs through a local server, using Python's multiprocessing client. A call updates the UI with the options it specifies and leaves the rest as set in the UI. [This class in Weidr](https://github.com/tomhallmain/Weidr/blob/master/extensions/refacdir_client.py) is an example client.

To configure the server port, copy `examples/config_example.json` to `config.json` in your user configs directory and edit it there.

## Build

`python build_exe.py` builds the UI into a single executable with [Nuitka](https://nuitka.net): `dist/RefacDir.exe` on Windows, `dist/RefacDir` on macOS and Linux. Build on each operating system you want an executable for; Nuitka does not cross-compile.

Prerequisites:

- Python with `venv` and `pip`. The script creates `.venv-build` from `requirements-build.txt` so nothing else in your environment is bundled; `--current-env` builds with the running interpreter instead.
- A C compiler: Visual Studio Build Tools on Windows (or let Nuitka download MinGW), Xcode Command Line Tools on macOS, `gcc` on Linux.

The build checks itself with `RefacDir --smoke-test` before finishing. Extra arguments are passed to Nuitka, e.g. `python build_exe.py --jobs=4`. Each step is timed and logged to `build/logs/build_exe-<build id>.log`.

`python build_exe.py --with-headless` also builds `dist/RefacDirHeadless(.exe)`: the MCP server with no window (`app_headless.py`). Both executables include the `mcp` package.

Version and reproducibility:

- The version comes from the `VERSION` file at the repo root and shows in the executable's properties, with the build id in its description. The app logs its version and build at startup.
- Each build writes `build/nuitka/build_info.json` (version, build id, OQS, package versions, the commit it was built from), which is bundled, and `build/nuitka/build-requirements.lock.txt`, the build venv's `pip freeze`. `--lock=<file>` installs the build venv from such a file to repeat a build; delete `.venv-build` first for an exact copy.
- Nuitka and PySide6 are pinned in `requirements-build.txt` to a pair known to work.
- Before compressing the executable, the last step of a compile, the build waits until enough memory is free, because running out there loses the whole compile. The plugin that waits ships with [app-release](https://github.com/tomhallmain/release-tools); without app-release installed, the build warns and does not wait. `--min-free-memory=<GiB>` sets the amount; `0` turns the wait off.

Releases are published with `app-release <checkout>`, a separate tool installed with pipx ([release-tools](https://github.com/tomhallmain/release-tools); its README lists the options). It rebuilds any executables in `dist/` that are behind the checkout and publishes them as a GitHub release. Note that `build_info.json`, and so the executable, contains the path of the checkout it was built from.

`--with-oqs` (for either build) adds quantum-safe key encapsulation from [liboqs](https://github.com/open-quantum-safe/liboqs-python): the build installs liboqs-python and bundles the liboqs library it loads. If liboqs is not installed yet, liboqs-python builds it on first import, which needs git, CMake and a C compiler; or set `OQS_INSTALL_PATH` to an existing install. A build without OQS cannot read a settings cache that was encrypted with OQS keys (one written by a source checkout that has liboqs): it starts with empty settings and leaves the cache file untouched. Build with `--with-oqs` if your existing cache uses OQS keys.

What the executable includes and leaves out:

- The test suite and pytest are included, so the Run tests window works.
- Not included: liboqs unless built `--with-oqs`, and image categorization (it needs Weidr and its models). 7-Zip stays an external program.
- User data is not stored next to the executable. Configs, caches and logs live in `%LOCALAPPDATA%\refacdir\` on Windows and `~/.local/share/refacdir/` elsewhere, shared with a source checkout on the same machine and account.
- The first start unpacks the executable to `unpacked/refacdir-<build time>` (`refacdir-headless-<build time>` for the headless build) in the same app data folder. Each executable removes the folders its older builds left there at startup, skipping any a running copy still uses.
- Crashes in native code (Qt, liboqs) leave a Python stack trace in `logs/faults.log` in the app data folder. A build also checks at startup whether the checkout it was built from has changed since, and says so.
- Started from a terminal on Windows, the executable prints its log there, but the terminal does not wait for it: the prompt is drawn at launch, so after you close the app the terminal looks stuck until you press Enter. Use `start /wait dist\RefacDir.exe` to make it wait.
