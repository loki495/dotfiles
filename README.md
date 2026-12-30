# Dotfiles

[![Test dotfiles install](https://github.com/loki495/dotfiles/actions/workflows/ci.yml/badge.svg)](https://github.com/loki495/dotfiles/actions/workflows/ci.yml)

Personal dotfiles for an Arch/Garuda Linux desktop (Hyprland + waybar) and a set of
PHP/Laravel/OpenCart dev-tooling scripts. Managed as a single repo, symlinked into
place by `install.sh`.

## Installation

### Prerequisites

Bash and standard Linux file utilities. Neovim downloads also need `curl` and
`tar`; parser installation needs `git`, Node/npm, a C/C++ compiler, and tree-sitter-cli.
The complete desktop setup targets Arch/Garuda. On other Linux distributions or
shared hosting, select the sections you need, for example `./install.sh bash git neovim`.
`bin-tools` can reuse installed ripgrep and Composer on any distribution; automatic
package installation for missing copies uses Arch's `pacman`.

### Steps

1. **Clone the repository:**
   ```bash
   git clone https://github.com/loki495/dotfiles ~/dotfiles
   cd ~/dotfiles
   ```
   The path matters — `bash/bashrc` and several configs reference
   `~/dotfiles/...` unconditionally, so a clone anywhere else leaves those
   pointing at nothing.

2. **Run the installer:**
   ```bash
   ./install.sh              # default sections; systemd and traefik are skipped
   ./install.sh --list       # list available sections
   ./install.sh bash git     # run only the named sections
   ```

`install.sh` is a thin entrypoint: it checks the commands it needs, then runs
each numbered section in `scripts/install/` in order, using a separate Bash
process for each. Each section is also a standalone script (`./scripts/install/10-bash.sh`), so re-running just the one
you touched is the normal way to work here.

| Section | Links / does |
| --- | --- |
| `bash` | `~/.bashrc`, `~/.dircolors` |
| `git` | `~/.gitconfig` |
| `desktop-config` | `~/bin`, and `~/.config/{hypr,waybar,fish,wireplumber}` |
| `systemd` (opt-in) | `~/.config/systemd`, then reloads an available systemd user session |
| `ai-tools` | `~/AGENTS.md` and `~/.claude/*`; also opencode, Codex and Antigravity config, each skipped unless that tool is on `PATH` |
| `neovim` | Installs/verifies Neovim, then links `~/.config/nvim` |
| `traefik` (opt-in) | `~/www/traefik`; needs the private repo (see [Traefik](#traefik-traefik)) |
| `bin-tools` | Checks ripgrep/Composer and downloads PHP tools into `~/.local/bin` |
| `private` | Links your private dotfiles repo in (see [Private dotfiles](#private-dotfiles)); does nothing when `~/.dotfiles-private` does not exist |

Existing files, directories, and custom symlinks that a link replaces are moved to
`~/.dotfiles-backups/<run timestamp>/<path relative to $HOME>` (for example
`~/.dotfiles-backups/20261003-193612/.config/hypr`). One install run shares a single
timestamp, so each run's backups sit together; a second backup of the same path in
one run gets `.1`, `.2`. Nothing is backed up when its exact content is already
kept, either because it matches the repo version or an earlier backup, so reruns
don't pile up duplicates. Targets outside `$HOME` go under `_absolute/<full path>`.
Set `DOTFILES_BACKUP_ROOT` to keep backups elsewhere. Re-running an unchanged link is
a no-op. Parent directories such as `~/.config` are created when needed, including
when you run a section on its own. The installer does not source your new `.bashrc`;
open a new shell after installation.

The `neovim` section prompts for how to install Neovim itself:

- **User-local:** installs versioned releases under `$HOME/.local/opt/neovim`, symlinked to
  `$HOME/.local/bin/nvim`. Make sure `$HOME/.local/bin` is on `PATH`.
- **Global (needs `sudo`):** installs versioned releases under `/opt/neovim`, symlinked to
  `/usr/local/bin/nvim`.

Set `NVIM_INSTALL_CHOICE=1` (user-local) or `2` (global) to answer that prompt
non-interactively. To install or reinstall Neovim on its own later:
`./install_neovim.sh --user` or `sudo ./install_neovim.sh --global`.

An existing `nvim` is kept only if `nvim --version` succeeds. Use `--force` to
install a new release anyway. Linux x86-64 and ARM64 release assets are selected
automatically; other operating systems/architectures get an explicit error.
Downloads must succeed and the new binary must run before the executable link is
changed. Earlier installations and `~/.local/share/nvim` plugin/parser data are
preserved. The installer writes managed `nvim` and `vim` definitions into
`~/.local/share/dotfiles/neovim.bash` and `neovim.fish`. The repository's Bash and
Fish configs load these after local customizations, overriding stale editor aliases
without editing those customizations. Open a new shell after installation. With
other shell configs, source the matching file at the end of your own local config.
Standalone global installs write aliases for the installing account (root under
sudo); use a user-local install for a shared host. Failed symlink creation restores
the previous target automatically.

**Older glibc / shared hosting:** when a binary cannot run because of glibc,
the installer offers either Neovim's [legacy builds](https://github.com/neovim/neovim-releases)
or a build from source on that host. Upstream labels the legacy builds unsupported.
Both paths check the resulting binary and clean headless startup before changing
the executable link. System glibc is never replaced. Without an interactive
terminal the installer stops with explicit retry instructions:

```bash
./install_neovim.sh --user --legacy
./install_neovim.sh --user --source
# Or through the section installer (choose one):
NVIM_INSTALL_CHOICE=1 NVIM_LEGACY=1 ./install.sh neovim
NVIM_INSTALL_CHOICE=1 NVIM_SOURCE=1 ./install.sh neovim
```

Source builds need working Git, Make, CMake, and C/C++ compilers; Ninja and gettext
are recommended by [upstream's build instructions](https://github.com/neovim/neovim/blob/master/BUILD.md).
The build downloads its dependencies and uses two jobs by default; set
`NVIM_BUILD_JOBS` to adjust this for a shared host. A user-local build does not need
sudo, but the host must provide compatible build tools. It builds the current
stable release into a separate directory and preserves previous installs on failure.

Application installs do not install plugins or treesitter parsers. Parser/query
commands now exit nonzero if any requested language fails, while keeping successful
installs. On a non-Arch host, install the required build tools with your package
manager first.

### Rerunning the installer

Matching config symlinks are left alone. Replaced configs remain in
`~/.dotfiles-backups/`; they are not merged into the new active configuration. A working
Neovim binary is skipped unless `--force` is specified. Forced binary installs
keep older versions and executable backups.

Parsers, queries, generated aliases and downloaded tools use atomic replacement.
Identical files are skipped; the previous version of a changed file is copied to
the same `~/.dotfiles-backups/<run timestamp>/` tree, again only when that exact
content isn't already kept. Keep personal query overrides
in `nvim/after/queries/` rather than editing generated query files. Parser builds
still run on repeat, so rerunnable does not mean no network or build work.
`--node-provider` is an npm-managed dependency update and can change its package
files; it is not a general-purpose backup of that directory.

The default installer changes desktop, Git and AI configuration as well as Neovim.
To update only highlighting, use `--parsers` and `--queries`. Preserving old files
does not mean all custom settings stay active after a config is replaced.

### Native syntax highlighting

Neovim 0.12+ runs highlighting through `vim.treesitter`, without the
nvim-treesitter plugin. Install the external grammars and their queries together:

```bash
./install_neovim.sh --parsers
./install_neovim.sh --queries
```

This covers Bash, Markdown, PHP, JavaScript/JSX and Blade, alongside the existing
HTML, CSS, YAML, TypeScript/TSX, Vue, JSON, Rust and TOML setup. Markdown uses
Neovim's bundled parsers and queries. Blade keeps the `php` filetype for PHP tools,
but uses its own grammar for highlighting. Embedded PHP, HTML, JavaScript and CSS,
Bash heredocs and Markdown code fences are checked with representative fixtures.

External grammars and query assets are pinned together in
`scripts/install/treesitter-versions.sh`. Most queries are data from a compatible
archived nvim-treesitter snapshot; Blade uses matching upstream grammar/query
revisions. The archived plugin's Lua code is never loaded. Inherited query files
such as `php_only`, `ecma`, `jsx` and `html_tags` are installed automatically.
Two small native query directives handle heredoc language names and script MIME
types. Update pins together and run the capture tests when upgrading these assets.

Missing or incompatible parsers/queries produce a warning and fall back to regular
syntax highlighting. Restart Neovim after replacing parsers. Use `:Inspect` to
check token captures and `:InspectTree` to inspect embedded-language parsing.
Indentation uses the `nvim-treesitter` plugin's `indentexpr` (set per buffer when native
highlighting starts and an `indents` query exists); textobjects are not configured.

### Post-install

- **Neovim:** plugins install automatically on first run via lazy.nvim. The Wilder
  plugin also needs Python 3 and its `pynvim` provider (`python-pynvim` on Arch).
  Tailwind Tools also uses the Node provider. With working Node.js and npm, run
  `./install_neovim.sh --node-provider` to install it under your home directory
  without sudo or a global npm install. Neovim loads this host before plugins.
  This separate step keeps binary-only installation usable on hosts without Node.
  Existing plugin installations should run `:UpdateRemotePlugins` afterwards.
  For a fresh setup, run `nvim --headless "+Lazy! sync" +qa` to finish plugin builds.
- **Claude Code:** `ai/settings.json` is your user-level Claude Code settings file
  (`~/.claude/settings.json` links to it), and its own hook commands use `$HOME`.
  Sessioneer's five hooks are committed there as `$HOME/www/personal/sessioneer/...`
  (Sessioneer's **Install hooks** may rewrite them with the absolute path of its
  checkout), so they assume that checkout; on a machine without Sessioneer, delete them. Claude Code reads no user-level `settings.local.json`
  (`settings.local.json` exists only per project, as `.claude/settings.local.json`), so
  there is no separate user-wide place for such hooks. `ai/settings.local.json.example`
  is a template for personal hooks you merge by hand into `settings.json` or copy into
  one project's own `.claude/settings.local.json`; nothing here assumes Sessioneer exists.
- **Claude Code plugins:** `enabledPlugins` in `ai/settings.json` lists the plugins:
  `true` ones are in use, `false` ones are installed but kept off because every enabled
  plugin's skills and agents are listed in each session's context (turn one on in a
  project's own `.claude/settings.json` when it's needed there). claude.ai connectors
  (Claude Docs, Drive, ...) are kept out of local sessions the same way with
  `disableClaudeAiConnectors`. Install any missing on
  a new machine with `claude plugin install <name>@claude-plugins-official`. Some need
  extra setup:
  - The LSP plugins call language servers from `PATH`:
    `npm i -g intelephense typescript-language-server typescript pyright` (npm's global
    prefix is `~/.npm-global`, which `config.fish` and `bashrc` add to `PATH`), plus
    `clangd` from the system package manager.
  - `github` reads `GITHUB_PERSONAL_ACCESS_TOKEN` from the environment. Set it in the
    untracked `~/.config/fish/config.local.fish` (`chmod 600` it), never in a tracked file.
  - `laravel-boost` is disabled globally: Boost is per project. A Laravel project that
    requires `laravel/boost` gets its own `.mcp.json` from `php artisan boost:install`.
    That file runs `php artisan boost:mcp` with the host PHP, so for a containerized
    project change it to `docker exec -i <container> php artisan boost:mcp`.
- **Systemd and OpenCode:** default installation never reloads systemd or starts
  services. AI-tool configuration links can be installed on shared hosts without
  systemd. To opt in on a desktop with a running user session:
  ```bash
  ./install.sh systemd
  # Review your units first; starting OpenCode is a separate explicit action:
  systemctl --user enable --now opencode-serve.service
  ```
  Explicit systemd setup checks the user session before modifying configuration.
  Hosts without one get a clear error. This does not disable any services you
  previously enabled.

### Private dotfiles

This repo is public, so anything sensitive or specific to one machine lives in a
separate private repo cloned to `~/.dotfiles-private` (override with
`DOTFILES_PRIVATE_ROOT`). Nothing here depends on it: the `private` section is a
no-op without it, and CI runs without it. When it exists, `./install.sh private`
symlinks these into this checkout, all of them gitignored here:

| Private repo path | Linked to | What it is |
| --- | --- | --- |
| `ai/CLAUDE.private.md` | `ai/CLAUDE.private.md` and `~/.claude/CLAUDE.private.md` | Home-network notes (hosts, DNS, tunnel). `ai/CLAUDE.md` imports it with `@CLAUDE.private.md`. `~/.claude/CLAUDE.md` is a symlink to that file, so the notes are linked beside both. A missing import is skipped silently and the rest loads |
| `ai/skills/*`, `ai/codex-skills/*` | the same names under `ai/` | Skills that name real hosts and IPs |
| `systemd/user/*` | `.config/systemd/user/*` | Units Sessioneer's `host-agent/install.sh` renders for one machine (absolute paths). `install.sh` rewrites them in place through the links |

An existing real file at a target is kept in `~/.dotfiles-backups/` (see above). `traefik/` is linked the
same way, straight into `~/www/traefik`, by the opt-in `traefik` section.

Not versioned anywhere: `ai/skills/synced/`, which Claude Code fills with the
skills your claude.ai account syncs (proprietary, named after your account ids,
rewritten every few minutes through the `~/.claude/skills` link).

## Tests

Fast offline regression tests cover broken binaries, old-glibc errors, rejected
downloads, preserved data/backups, missing directories, argument handling, and
parser/query failures. They refuse to run outside a disposable Docker container:

```bash
docker build -t dotfiles-installer-tests - <<'EOF'
FROM node:22
RUN apt-get update -qq && apt-get install -y -qq fish jq
EOF
docker run --rm --network none -e DOTFILES_TEST_CONTAINER=1 \
  -v "$PWD:/repo:ro" dotfiles-installer-tests python3 /repo/tests/test_installers.py
```

The full Python suite includes these installer tests and also runs in that disposable container.
The hook tests require `jq`:

```bash
docker run --rm --network none -e DOTFILES_TEST_CONTAINER=1 \
  -v "$PWD:/repo:ro" -w /repo dotfiles-installer-tests python3 -m unittest discover -s tests
```

The backup-tools test checks that `backup-tools/common-git` never commits on a remote site
unless `AUTO_COMMIT_REMOTE=true`. It uses a stubbed `ssh` in a temp directory, so it is safe
to run on the host:

```bash
python3 tests/test_backup_tools.py
python3 tests/test_dibs_measure.py
python3 tests/test_token_usage.py
python3 tests/test_rules_export.py
python3 tests/test_rule_inject_hook.py
python3 tests/test_dibs_block_hook.py   # stub Dibs CLI, throwaway git repo
python3 tests/test_agent_pid.py         # isolated process-tree identity checks
python3 tests/test_read_guard_hook.py
python3 tests/test_quota_check_hook.py  # fake quotas and CLI; never launches an agent
```

The full install/highlighting suite below also requires a throwaway container:

```bash
export PATH="$PWD/scripts/ci/stubs:$PATH"
DOTFILES_CI_TEST=1 scripts/ci/test-install.sh
```

Runs the real `install.sh` against `$HOME`, so it requires the explicit
`DOTFILES_CI_TEST=1` opt-in and is meant for a throwaway container, not your own
machine. The stubs on `PATH` stand in for `systemctl` and `sudo`, which a
container has no working equivalent of.

`.github/workflows/ci.yml` runs both Python test files (in a `node:22` container) and this
install suite (in an `archlinux:latest` container) on every push. See "Install & CI" below for what it covers.

## Repository structure

### Desktop (`.config/`)

Hyprland + waybar is the live desktop environment; a prior i3/sway/polybar-based
setup has been removed (see "Removed" below).

- `hypr/` — Hyprland compositor config. **Lua-based** (`hyprland.lua` +
  `settings/*.lua`) since Hyprland 0.57 dropped the old hyprlang `.conf` format;
  `settings/` is split by concern (binds, look, rules, autostart, input). `scripts/`
  holds helper scripts invoked from binds/autostart (screenshot, lock, idle,
  dock-toggle, etc.). `hypridle.conf` is a separate daemon (hypridle) that still
  uses its own `.conf` format — unrelated to the compositor's own config format.
- `thunderbird/userChrome.css` — hides the main window's close button, since closing it
  quits Thunderbird. Hyprland starts Thunderbird hidden in the `mail` special workspace;
  `SUPER + F2` shows or hides it and `SUPER + SHIFT + Q` hides it. The installer does not
  link the stylesheet: symlink it into `chrome/` in your Thunderbird profile and set
  `toolkit.legacyUserProfileCustomizations.stylesheets` to `true`.
- `waybar/` — status bar config + `scripts/` (workspace buttons, brightness,
  network, todo tray, etc.), with separate profiles for the laptop panel (`eDP-1`)
  and TV output (`HDMI-A-1`).
- `fish/` — Fish shell config, aliases, tab-completions, Catppuccin Mocha theme.
- `alacritty/` — terminal emulator config (`alacritty.toml`).
- `starship.toml` — the Starship prompt config that `fish/config.fish` initialises;
  `starship_cat.toml` is an alternate theme. The installer does not link either:
  `ln -s ~/dotfiles/.config/starship.toml ~/.config/starship.toml` (Starship reads that
  path, or `STARSHIP_CONFIG`).
- `wireplumber/` — PipeWire/WirePlumber audio routing rules.
- `phpactor/` — PHP language server config (used by both editor configs below).
  Neovim shares one executable selection for PHPActor commands and its LSP:
  `~/.local/bin/phpactor`, Mason, PATH, then phpactor.nvim's own install under
  Neovim's data directory. If none exists, the plugin offers to install into its
  own directory. Update externally installed copies through their original installer.
- `systemd/user/` — user units: clipboard sync, a Unison dev-sync job, a
  `cloudcli` (Claude Code UI) unit, the codex remote-control check and
  `claude-changelog-review.timer` (Wed and Sat 12:00, `Persistent=true`), which starts a
  Sessioneer session from `ai/scheduled/changelog-review.md` to review the Claude Code
  changelog and file Sessioneer follow-ups in Dibs, and `dibs-reconcile.timer` (hourly), which runs
  `ai/scripts/dibs-reconcile.py` (start it once with `systemctl --user start dibs-reconcile.timer`). `atlas-refresh-nightly.timer` (03:50) runs `ai/scripts/atlas-refresh.py run --nightly`,
  `curator-light.timer` (hourly) and `curator-heavy.timer` (02:30) run `ai/scripts/curator.py` through
  `curator@.service` (the heavy timer is enabled, the light one is not; see `ai/scripts/README.md`), and
  `claude-job-search-audit.timer` (the 1st of the month, 04:30) starts a Sessioneer session from
  `ai/scheduled/job-search-audit.md`. The units
  Sessioneer generates (its socket-activated host agent, the push-check and
  quota timers, the Codex, OpenCode-events and Claude headless services, and
  `opencode-serve.service`) carry one machine's absolute paths, so they are not
  tracked here: they live in the private repo (see "Private dotfiles") and are
  produced by Sessioneer's `host-agent/install.sh`.

### Editor

- `nvim/` — Neovim config (Lua), the only editor config in the repo. `lua/andres/`
  is the main tree: `lazy.lua` (plugin manager bootstrap + spec list), `remap.lua`,
  `autocmds.lua`, `highlighting.lua` (native Tree-sitter), `functions.lua` (custom user commands), `php_dev.lua` (helpers
  for building/testing a local `php-src` checkout). `after/plugin/*.lua` holds
  per-plugin config (fugitive, harpoon, telescope, undotree, oil,
  lsp, luasnip, wilder, etc.).

### Shell & install

- `bash/` — `bashrc`, `dircolors`, and `lib/{common,colors,echos,pushdpopd}` —
  shared helpers sourced by the backup-tools scripts (SSH/MySQL config loading,
  colored output, pushd/popd wrappers).
- `install.sh` / `install_neovim.sh` — top-level dotfiles installer and standalone
  Neovim installer (see Installation above).
- `bin/weekly-cleanup` — cron script: prunes pacman cache, dangling Docker
  images/volumes, old journal logs, `/tmp`.
- `bin/log-notifications.sh` — tails desktop notification bodies via `dbus-monitor`
  (dev/debug tool, not wired into any service).

### Install & CI (`scripts/`, `.github/`)

- `scripts/install/` — the numbered sections `install.sh` runs
  (`10-bash.sh` … `90-private.sh`), plus `lib.sh` with the shared
  `backup_and_link`/`section_header`/`command_exists` helpers. Adding a section
  means dropping in a new `NN-name.sh`; `install.sh` discovers it by filename,
  and `--list` picks it up with no registration step.
- `scripts/ci/test-install.sh` — the driver CI runs. Executes the real
  `install.sh` end to end, then `assert-symlinks.sh`, then `install_neovim.sh`
  in both `--parsers` and `--queries` modes, a lazy.nvim plugin bootstrap, and
  `test-nvim-highlighting.sh`. Gated behind `DOTFILES_CI_TEST=1` because it
  writes real dotfiles into `$HOME`.
- `scripts/ci/assert-symlinks.sh` — asserts every symlink each install section
  is supposed to create actually resolves back to this repo. Runnable on its own
  against a throwaway `$HOME`.
- `scripts/ci/test-native-highlighting.lua` — checks actual token captures and
  language injections for the five common file types, plus diagnostic fallback
  when parsers or queries fail. Runs without the plugin manager.
- `scripts/ci/test-nvim-highlighting.sh` — opens each fixture in
  `scripts/ci/fixtures/` (PHP, TS, TSX, Vue, Rust, JSON, YAML, TOML, HTML, JS,
  shell, Markdown, Blade) in a real tmux + Neovim session and asserts genuine per-token
  treesitter highlighting, rather than Neovim's legacy regex fallback silently
  standing in for it.
- `scripts/ci/stubs/{sudo,systemctl}` — put on `PATH` for the CI run so the
  systemd and pacman-fallback paths execute in a container with no user systemd
  session and no sudoers.
- `.github/workflows/ci.yml` — runs the above on every push, in an
  `archlinux:latest` container with `HOME` forced to `/root` and the checkout
  symlinked to `$HOME/dotfiles` (the hardcoded-path requirement noted under
  Installation).

### `bin/` — personal CLI utilities

Git helpers (`git-rr`, `git-summary`, `rebase-chain`, `git-root-path.php`), system
utilities (`battery_level_alarm.sh`, `hybrid-sleep`, `pulseaudio-control`,
`reboot-needed-check.sh`, `find-dupes`, `clear-hd-space.php`), an OpenCart
package-mapping tool (`oc`), Claude Code/tmux helpers (`claude-quota`,
`tmux-sessions`), `sessioneer` (a wrapper that launches Claude sessions in the
Sessioneer repo; symlink it into `~/.local/bin` so agents' shells find it), a Docker SQL-import helper (`import-sqlgz-files-docker.sh`),
an email notifier (`notify-email`, via curl's SMTPS support — see
backup-tools/README.md), and misc desktop scripts (`new-reddit-wallpaper`,
`dmenu-clear-cache`, `pushbullet-message`, `open-nvim`).

`rg`, `phpactor`, `composer`, `phpbrew`, `phpcs`, and `phpcbf` are fetched by
`scripts/install/80-bin-tools.sh` rather than committed — `rg` and `composer`
via pacman, the rest as standalone release binaries/phars. `todo-tray` stays
committed (2.3 MB, personal Qt tool with no other surviving source) — see
"Known rough edges". `mcphost` and its wrapper `boost-query.sh` were removed
outright (an unadopted experiment; mcphost's upstream is archived).

### `backup-tools/` — remote-site backup/clone toolkit

Bespoke toolkit for pulling git repos + MySQL dumps from many remote sites into
`~/backups/<site>/`. See `backup-tools/README.md` for the full `backup.conf`
schema and behavior notes (including that `pull` and `push` only auto-commit uncommitted
changes on the **remote** site when `AUTO_COMMIT_REMOTE="true"`). Highlights: `mysqlbk` (per-table parallel dump),
`full-backup`/`check-backup` (orchestration/status), `clone-site` (clone a site
into a fresh local/remote target), `push`/`pull` (git sync), `check-*` (health
checks: disk space, stale backups, htaccess, etc.), OpenCart packaging
(`oc-package`, `oc-copy`).

### PHP (`php/`)

A small installable PSR-4 package (`loki495/php-lib`, see `composer.json`). It has no dependencies; run `composer install` in
`php/` to generate the untracked `php/vendor/` autoloader that `bin/clear-hd-space.php` and
`misc/cron/cronlog.php` include:
- `src/Core/Config.php` — INI-file config loader.
- `src/Helpers/HDCleaner.php` — used by `bin/clear-hd-space.php` to prune old
  OpenCart error logs, sessions, and DB backup files by age.
- `src/Helpers/helpers.php` — global helpers (`dd()`, `echo_color()`,
  `fix_home_dir()`).

`opencart/dirs-list.txt` / `file-list.txt` — a reference manifest of a stock
OpenCart 1.5.x install's directory/file structure, used by `bin/oc`
for change detection. Not executable code.

### AI agent config (`ai/`)

One shared config tree, linked into each agent's own expected location by
`scripts/install/50-ai-tools.sh` — so a skill or hook is written once rather
than per tool.

- `RULES.md` — the one shared rule set for every agent, kept to principles, the hard rules and
  pointers (about 2k tokens). The detailed rules are Dibs `rule` records exported by
  `scripts/rules-export.py` to `rules.md` (public) and `~/.dotfiles-private/ai/rules.private.md`
  (private); the `rule-inject` hook delivers the relevant ones at the moment they apply, other agents
  read the exports (see "Hooks" below). Scheduled checks and wake-ups use `at`
  (package `at`, `sudo systemctl enable --now atd`); the job runs `sessioneer --resume <conversation id>`
  under `env -i`, because `at` copies the scheduling session's environment and Sessioneer would treat
  the job as that session. `CLAUDE.md` is the Claude Code
  entrypoint (imports `RULES.md`, adds the context-window note). `AGENTS.md` is the
  vendor-neutral entrypoint, linked to `~/AGENTS.md` and read natively by Codex and
  Antigravity's `agy`; opencode lists `~/.claude/RULES.md` in its `instructions`.
- `skills/` — Laravel, Livewire, Pest, OpenCart, Rector, DB, frontend and git
  conventions, plus infrastructure/backup runbooks and an orchestrator-worker
  pattern for multi-agent runs.
  `skills/session-flow/` holds the one continue, park, rotate and cleanup state table, its
  `thresholds.conf` (read by the context-budget hook), the receiver choice and the duty to archive the
  sessions you spawned; its Codex wrapper is `codex-skills/claude-import-session-flow`.
  Quota-limited work can automatically continue across agents and eligible profiles without
  repeating the launch question. Each receiver must meet the remaining step's required model
  tier, effort, tools and permission constraints. Checkpoints carry those requirements and the
  authorization through successive handoffs. An explicit wait, provider/account restriction or
  `Auto-continue: off` takes precedence; if no capable receiver fits, the work parks. The workflow
  uses an explicit-model fresh launch when cross-agent rotate would discard model and effort.
  It is proactive agent behavior; an already dead source still needs an active takeover session.
- `commands/` — `cherry-pick-to`, `commits`, `dibs`, `job-search-audit`, `project-bootstrap`, `ship`
  (commit and ship using each repo's own flow), `rotate` (asks `sessioneer --next` whether to
  continue, checkpoint, rotate, park or wait, cleans up, asks every open question, then continues
  the plan here or hands off to a fresh session it launches), `takeover` (the dead-session path:
  reads a session that ended without a handoff, takes ownership safely, then archives it), and the
  three-command `feature-atlas` toolchain (full
  scan, single subsystem, audit report), which keeps each project's feature
  inventory as a Dibs issue plus one comment per subsystem (`.ai/feature-atlas/`
  files when Dibs is unreachable).
- `agents/` — `code-reviewer`, `legacy-auditor`,
  the four `feature-atlas-*` roles (scout, mapper, auditor, synthesizer)
  those commands drive, and the six `persona-*` agents (designer, test-builder,
  implementer, runner, interpreter, closer), thin pointers into the prompts in
  `skills/orchestrator-worker/personas.md`.
- `hooks/` — Claude Code hooks, listed under "Hooks" below.
- `ponytail/` — ponytail plugin config (default `lite` mode), linked to
  `~/.config/ponytail/`.
- `lessons/` — an accumulated store of findings carried between sessions.
- `scripts/` — helper scripts, run by hand, not linked anywhere. `dibs-measure.py` is the repeatable
  workflow measurement (atlas drift, push-vs-atlas, dead claims); `dibs-reconcile.py` is the hourly
  invariant check that keeps a standing findings issue in Dibs and refreshes the rule export;
  `rules-export.py` writes the rule records to `rules.md`; `curator.py` is the unattended Dibs curator
  (idle-gated timer runs, config and pass prompts in `ai/curator/`); see `ai/scripts/README.md`.
- `settings.json`, `settings.local.json.example`, `statusline-command.sh` — Claude
  Code settings and a custom statusline, portable (`$HOME` throughout). The default model is
  `opusplan` (Opus in plan mode, Sonnet otherwise) and `CLAUDE_CODE_SUBAGENT_MODEL=sonnet` keeps
  subagents off Opus unless a launch names a model. The installer links the same files into
  `~/.claude-work` (a second account profile via `CLAUDE_CONFIG_DIR`) when that directory exists;
  profile-only settings go in that profile's `settings.local.json`.
  `settings.local.json.example` is a copyable template for personal hooks (it assumes
  a Sessioneer checkout at `~/www/personal/sessioneer`); see Post-install. Sessioneer's
  own hook entries in `settings.json` assume that checkout at `$HOME/www/personal/sessioneer`.
- Large skills and commands are a small core (`SKILL.md` or the command file, about 5 KB, with a decision
  tree) plus reference files read on demand: next to the skill (`skills/git-workflow/`,
  `skills/orchestrator-worker/`) or, for commands, under `ai/reference/<command>/`
  (`project-bootstrap`, `job-search-audit`), since `commands/` entries all become commands. Rule text
  lives in Dibs rule records, not in these files.
- Per-tool adapters over the same content: `agents-opencode/` (opencode's own
  agent format), `codex-skills/` (wrappers importing the shared skills into
  Codex), `gemini-config-skills.json` (points `agy`'s global skill discovery at
  `ai/skills`), `gemini-config-mcp.json` (agy's MCP servers) and `opencode.jsonc`
  (opencode's config: instructions, plugin, MCP servers). Both MCP entries start the Dibs
  server through `sh -c` so `$HOME` expands and `DIBS_CLIENT_PID=$PPID` hands Dibs the agent's
  own PID; they assume a Dibs checkout at `~/www/personal/dibs`. Each is linked only if that tool is on `PATH`.
  Codex's `config.toml` is machine state Codex rewrites itself (trusted projects, hook hashes), so it is
  not linked: `scripts/install/codex-merge-config.sh` merges `codex/config.managed.toml` (plus
  `~/.dotfiles-private/ai/codex/config.managed.toml` when that repo is cloned) into it as one
  `# BEGIN/END dotfiles-managed` block, replacing any hand-made table of the same name, and leaves the rest alone.
  The managed fragment also sets `sandbox_workspace_write.network_access = true`: Codex's Linux
  sandbox otherwise denies `connect()` for every socket family, including Sessioneer's host-agent
  socket, so `sessioneer --peers/--send/--usage` cannot run from a workspace-write session.

This repo's own root-level `.claude/settings.local.json` is separate again from both
of the above — Claude Code's project-scoped local permission allowlist, applying only
to sessions run inside this checkout, not part of the linked `ai/` tree.

`.ai/` (distinct from `ai/`) holds this repo's own working notes — `lessons/` for what
past initiatives turned up.

#### Hooks

`rtk` (Rust Token Killer) is a token-saving CLI proxy: a Claude Code hook rewrites Bash commands
(`git status` becomes `rtk git status`) and filters their output, cutting up to 90% of it. Run
`rtk gain` for savings analytics, `rtk gain --history` for command history, `rtk discover` to find
missed opportunities in Claude Code history, and `rtk proxy <cmd>` to run a command unfiltered. If
`rtk gain` fails, the wrong binary (reachingforthejack/rtk, Rust Type Kit) may be installed.

All projects:
- **Push guard** (`hooks/push-guard.sh`, PreToolUse on Bash): any command containing `git push`
  (including `rtk git push` and chained commands) forces a permission prompt showing the exact
  command, whatever the permission mode or allow rules. In a repo with a feature atlas it first
  denies the push when a subsystem's owned files changed since that subsystem's `Verified at` (or
  its stamp is no longer on the branch), naming the subsystems; Dibs unreachable skips only that
  check (`hooks/atlas-helper.py`, atlas cached 5 min). Every push (stateless, so a second push shows it
  again) also lists the unpushed commits (`git log --oneline` from `@{push}`, else `@{upstream}`, "as of
  last fetch"; a note when there is no upstream) and any risky flags (`--force`, `-f`, `--force-with-lease`,
  `--delete`, `-d`, `--no-verify`, `--mirror`, `:branch`), both in the prompt and as context for the model.
- **Rector guard** (`hooks/rector-guard.sh`, PreToolUse on Bash): denies `rector process` and `composer rector:apply` unless the command has `--dry-run`; test `tests/test_rector_guard_hook.py`.
- **Commit gate** (`hooks/commit-gate.sh`, PreToolUse on Bash): at `git commit` it denies a message or
  staged `.md` addition that cites a Dibs number (a "Dibs" or `todo_show` call followed by a number; rule 737) and a
  `Claude-Session:` trailer (rule 738); it also denies a message
  that says docs were updated (a `Docs: updated` line, or prose such as "README updated") when no
  documentation file (`.md`, `.rst`, `docs/`) is in the commit (a test file does not count);
  otherwise it only adds context: a code-only commit without docs/tests (add them or say
  `Docs: n/a (reason)`) and the atlas subsystems the commit touches (update and stamp them after
  committing). Commit messages never mention Dibs or the atlas.
- **Claim overlap** (`hooks/claim-overlap.sh`, PreToolUse on Edit/Write/MultiEdit/NotebookEdit): asks
  Dibs (`todo:agent:claims`, via `docker exec dibs-app`) whether the file lies inside the claimed
  `paths` of another live claim and, if so, adds a warning; never blocks, and says so when Dibs is
  unreachable. Claims list their paths through `todo_claim`'s `paths`.
- **Read guard** (`hooks/read-guard.sh`, PreToolUse on Read): denies a whole-file Read of a text file
  over `READ_GUARD_LINES` lines (default 400), telling Claude to use the Grep tool or LSP first and read with
  `offset`/`limit`; a Read with `offset`, `limit`, `pages` or `allow_large` passes, as do images, PDFs
  and notebooks. `READ_GUARD=off` disables it.
- **Batch read warn** (`hooks/batch-read-warn.py`, PreToolUse on `todo_show`/`todo_claim_status`): when a
  single-id call follows another one with no user turn between (read from the transcript), adds a
  reminder to use `ids`/`issueIds`; never blocks. `BATCH_READ_WARN=off` disables it.
- **Rule regression scenarios** (`scripts/rule-eval.py`): 13 one-line prompts sent to headless `claude -p` (no file or shell
  tools, Haiku by default), each checked by regex for the behaviour its rule requires. Run it after changing rules or
  `RULES.md`; a FAIL means read the reply. Baseline 2026-11-02: 11/13; rule 737 (the reply looked up the Dibs task instead
  of refusing to cite it) and rule 1310 (it only fires at a screenshot tool call, not on a stated plan) failed.
- **Atlas off the interactive path** (`scripts/atlas-refresh.py`): `atlas <subsystem>: <change>` lines from the
  dibs block land in `~/.local/state/dibs-atlas-hints.jsonl` and are written into the atlas parent under
  `## Pending since last refresh` (`sync-hints`). Generated hints use a marked block in that section;
  manually written notes are preserved. A git `post-merge` hook in each atlas repo (`install-hooks`)
  queues the repo; `run` refreshes its stale subsystems with one headless Sonnet `/feature-atlas-subsystem`
  session each, straight away if both Claude session and weekly quota are at most `ATLAS_QUOTA_MAX` (70),
  otherwise in the nightly batch (which stops above 90). `ATLAS_CLAUDE_PROFILE` selects the account
  (default `personal`) for both quota checks and the launched session; missing or hour-old usage defers. Each refresh turn is stopped (killed, so archived) as soon as it
  ends, since a session nobody kills keeps a dashboard row and a live-session slot, and a refresh that
  did not finish stays queued for the next run. After a successful turn, a fresh atlas check must
  confirm the same subsystem is current and retains its owned paths; unverifiable results stay queued.
  Hints from linked worktrees are associated with the canonical repo, and clear only when their
  commit is an ancestor of the verified refresh commit; ambiguous subsystem names stay pending.
  If a recorded hint repository can no longer be resolved, the existing pending section is retained
  until its identity is resolved.
  The job claims matching reconciler drift tasks while refreshing and releases them afterward; a claim
  conflict or release failure leaves the repo queued for retry. A merge that brought in commits by anyone but the repo's configured
  user is not queued, since the refresh runs an unattended auto-mode session over the repo. Sessions never refresh a stale atlas themselves, so the push guard
  only mentions staleness in its confirmation prompt.
- **Claude Dibs MCP** is registered by the AI tools installer in `~/.claude.json` and, when the work profile exists, `~/.claude-work/.claude.json`. The installer merges only the Dibs entry and backs up changed config. The managed launcher and Dibs block hook share `ai/scripts/agent-pid.py` to identify the same Claude process through intervening shells; their Dibs checkout is expected at `~/www/personal/dibs`.
- **Dibs block** (`hooks/dibs-block.py`; Stop via the stop gate, UserPromptSubmit, PreToolUse on every
  tool): applies the ```` ```dibs ```` block at the end of Claude's final message (`claim <id>`,
  `note <id>: …` as the claim's one checkpoint comment, `append <id> ## Section` with indented text,
  `done <id> sha=… [tests=…] [docs=…] :: summary`, `atlas <subsystem>: …` queued in
  `~/.local/state/dibs-atlas-hints.jsonl`) through the `todo:agent:*` CLI. It claims a task an incoming
  user prompt names as `dibs <id>` (not `/dibs`) at the start of a line or right after a claim verb
  (work on, continue, claim, take, resume, start, pick up, finish, handle, do); other mentions in prose
  claim nothing. Text Andres did not type is ignored: `<agent-message>` frames, `<system-reminder>`
  elements, everything from a `[Subagent hand-back]` marker on, delivered peer/subagent messages, and
  quoted or fenced text. Work lines ignore the same frames, hand-backs and quoted lines. It renews
  this session's claims at most every 15 minutes (`DIBS_BLOCK_BEAT_SECONDS`), and reports results
  on the next prompt. Validation: claim only an open
  task, note/append/done only on a task this session holds, done only with a commit that exists and is
  on the current branch (or `sha="none: …"`) and a summary. Each line applies once, so a re-sent block
  is safe; a refused line blocks the stop once with the reason. `DIBS_BLOCK_DRY_RUN=1` reports without
  writing; `DIBS_CLI` overrides the CLI (tests).
  **Bound sessions:** a session started with `SESSIONEER_TASK=<id>` (`sessioneer --task <id>`) claims that
  task once at its first prompt (retried on later prompts while Dibs is unreachable or the claim is
  refused; a live claim by someone else is reported once with the takeover path). The claim is stored as
  `bound` in the session state. For such a session `dibs <id>` text claims are skipped, only the bound
  claim is renewed, and the guard refuses `[work <other id>]` and `[work new]` lines with a warning;
  `[work none]` and `[work <bound id>]` stay allowed. An invalid value (not a positive integer) leaves
  the session unbound, which behaves as before. Dibs outages never block the prompt.
- **Orchestrator warning** (`dibs-block.py guard`): an orchestrator editing repository code receives
  one advisory per session to launch an implementer; `[work none]` exempts small edits. Role comes
  from `SESSIONEER_ROLE`, or from a two-second `sessioneer --show` lookup refreshed on each prompt.
  Missing roles and lookup failures pass through. Subagents, dry runs, scratch and plan/session/Dibs
  files are exempt. Warnings append to `~/.local/state/dibs-block/orchestrator-warnings.jsonl`
  (`DIBS_ORCHESTRATOR_WARN_LOG` overrides it) so false positives can be measured. A deny hook is a
  later decision after measurement; this warning does not deny an action.
- **Automatic names** (`dibs-block.py guard`): after a work line (`<id>`, `new`, or `none`) the hook
  renames the Sessioneer session to `<repo> · <goal>`, the repo name taken from the git common dir and
  the goal cut at about 50 characters on a word boundary. It reads `sessioneer --show <SESSIONEER_SELF>
  --json` and renames with `--set-name` only when `custom_title` is empty or absent, or equals the name
  the hook stored last; a `none` line renames only while `custom_title` is empty. A name set by hand
  or by a launcher (including `[worker]` titles) is never touched. The last name per session is stored
  in `~/.local/state/auto-name/` (`AUTO_NAME_STATE_DIR`), and a failed rename stores nothing, so it is
  retried. `SESSIONEER_BIN` picks the binary; without `SESSIONEER_SELF` the hook does nothing. Calls
  time out after 5 s and every failure is silent, so the hook never blocks. It needs a Sessioneer whose
  `--show --json` output has `custom_title`; restart the host agent after updating Sessioneer.
- **Claim required** (`dibs-block.py guard`, PreToolUse on all tools): write
  `[work <id, new or none> | <description> | <type>]` on its own line before related changes.
  Types are `code`, `tests`, `docs`, `git`, `db`, `live-site`, `dibs`, `infra`, and
  `research`, combined with `+`. For an id or `new` the hook claims the task (`new` creates a
  temporary one), delivers its rules, and includes the claim's capability token in the same context,
  so the session can call `todo_complete`, `todo_release` and `todo_comment` on its own claim.
  `none` is for small edits: it creates and claims nothing, delivers the rules and lessons, and allows
  changes until the next user prompt. A change with fresh rules is held once for review and retry.
  A change with no claim and no work line is denied twice, then allowed with a warning until the next
  prompt; the hook never creates a task by itself. Reads, scratch paths, subagents, and Dibs outages pass through; heredoc bodies and code operators
  such as `->`, `=>` and `>=` are data, never redirects. Work lines inside code
  fences are ignored. Mutations wait briefly for the pending transcript even with a held claim,
  so a newly written declaration can deliver its rules. Claims made outside the hook normally use
  the canonical conversation ID in the agent name. A legacy MCP label requires a successful native
  claim request/result in this session's transcript and validation of its exact capability token;
  a shared process ID alone never proves ownership. The external client keeps responsibility for
  completing or releasing that claim. For a read, an external claim may still incur the bounded
  transcript wait; this avoids contacting Dibs for ordinary reads. Use `[complete <id> | sha=... tests="..." | notes]` to complete
  a hook-owned claim at Stop, or release it explicitly.
- **Recovery checkpoints** (`dibs-block.py heartbeat/checkpoint`): save the goal, canonical session
  id, workdir, branch, bounded git status, time and next step in one living comment while preserving
  progress notes. Checkpoints refresh during work and at Stop, PreCompact and SessionEnd; they never
  complete or release a task. Hook-owned claims use a 90-minute lease, renewed at most every
  15 minutes. Claims made through another client keep that client's token and renewal responsibility.
  State and capability tokens remain private, with locked and atomic state updates.
- **Dropped-work recovery** (`dibs-block.py recover`, SessionStart): shows up to 20 dropped tasks
  across projects, with claim age, last-seen session activity time, worktree, dirty file count and commits
  ahead of the upstream branch. Dead unclaimed sessions appear only when their worktree is dirty or
  ahead; breadcrumbs older than 30 days are pruned. Prompts and task titles are never shown, and
  recovery never claims or runs work. A background refresh caches the list for 60 seconds in the
  hook state directory, so a first or stale result appears on a later session start. An unavailable
  service reports `dropped list unavailable` while retaining local breadcrumb results. The dropped
  response does not include the actual checkpoint time. Git fact scans disable configured fsmonitor
  hooks. Tests use a stub Dibs CLI and disposable Git repos.
- **Stop gate** (`hooks/stop-gate.sh`, Stop): first runs the Dibs block step (`dibs-block.py stop`),
  then collects every problem into one block. The reason asks the agent to fix them in one pass:
  re-send the complete reply in the section format, ending with `## Status`, and repeat any `dibs`
  block or `[complete ...]` line verbatim. The checks are:
  - a valid status line (rule 1226);
  - the section format, when `STOP_GATE_FORMAT=block` (below, default);
  - session leftovers with an owner for each item, and plan state, open-step count and ids checked
    against Dibs for every listed plan;
  - a refused `dibs` block line;
  - a plain-text question or `## Decisions for Andres` without `AskUserQuestion` in the turn (rule 930);
  - a `Continue in a different session:` status without a launch offer (below, default);
  - open claims, for any status, and idle sessions it spawned that are not archived, for completion
    statuses only;
  - the lesson check (below);
  - the checkpoint check (below).

  Continue and Waiting statuses keep the claim and renew its lease. The archive status requires a
  completion or release; continuing in another session requires a handoff and release.
  A repeated stop (`stop_hook_active`) is not blocked by the reply, question, offer, claim or lesson
  checks; it gets a warning instead. Dibs outages warn and allow. `DIBS_STOP_GATE=off` skips all checks
  but still applies the Dibs block step. A recently registered, user-owned entry in
  `dibs-stop-gate-skip` skips one-off sessions entirely.

  **Section format:** `hooks/stop-structure.py` checks the reply of a Sessioneer-tracked session
  (`SESSIONEER_SELF` set) against rule 1226. The reply opens with `## Result`. The optional headings
  `## Unverified`, `## Blocked by`, `## Decisions for Andres`, `## Waiting on` and `## Links` must be
  non-empty, unique and in that order. `## Status` comes last. It holds an optional `Now: <activity>`,
  then `This session: nothing left` or semicolon-separated leftovers each with `(owner: <who>)`,
  followed by one line per relevant plan and exactly one status phrase as the last line. Plan lines
  say `Plan <id>: closed` or `Plan <id>: N open steps: <id> (owner: <who>), <id> (NEXT: <actor and action>)`.
  A plan with no open children uses `0 open steps:`; it is only closed when Dibs says CLOSED.
  `All planned work is done.` is retired; use `Safe to archive this session.` and state plan
  completion on its Plan line. These lines replace `Done covers:`.
  `## Decisions for Andres` needs an `AskUserQuestion` call in the turn. `STOP_GATE_FORMAT` sets the mode:
  `block` (default) blocks the reply with the problems, `log` writes each would-be block to
  `format-notes.jsonl` and blocks nothing, and `off` skips the check.

  **Bypass:** a reply whose first line is `Format: plain (<reason>)` skips the sections when it has at
  most 8 non-empty lines, no decision or blocker section, no question, and a final status phrase other
  than a `Waiting on Andres to ...:` one. The session and plan lines are still required and count toward the
  eight-line limit. Accepted and refused bypasses are logged to `format-bypass.jsonl`.

  **Plan check:** `hooks/stop-plan-check.py` reads each listed plan through `DIBS_SHOW_CMD`
  (default `docker exec -u www-data dibs-app php artisan todo:agent:show`, with its id appended;
  eight-second timeout per read). It compares state, count and the complete set of open direct
  child ids. It also requires the relevant Plan line when `SESSIONEER_TASK` belongs to an open
  parent plan or is itself a plan with children. Each step needs owner or NEXT text; that text is
  not verified against Dibs. A missing or mismatched plan blocks in format block mode; log mode
  records it and off skips it. A repeated stop warns instead of blocking. An unavailable or
  unreadable Dibs response warns and allows that dependency check; local format errors still apply.

  **Style notes:** the helper notes, without blocking, a bare file path, session id or Dibs id, an
  exclamation mark, and filler words (`please`, `just`, `simply`, `quickly`, `easy`, `let's`). Notes go to
  `format-notes.jsonl`. `STOP_GATE_STATE_DIR` (default `~/.local/state/stop-gate`) holds both logs.
  `stop-gate-launch.py --peer` detects peer turns (the last user prompt starts with `[sessioneer peer:`);
  the gate passes that flag to the helper.

  **Launch offer:** `Continue in a different session:` blocks once unless the current turn called
  `AskUserQuestion` or the session already launched one (a successful `sessioneer --rotate` or
  `--workdir` launch, or `--next` reporting `auto-continued:`; dry runs do not count). The block asks
  the agent to offer the launch (recommended: launch now) and to run `sessioneer --rotate` on yes.
  `hooks/stop-gate-launch.py` reads the transcript; a task notification does not start a new turn. An
  unreadable transcript allows, a repeated stop (`stop_hook_active`) is not blocked again, and
  `DIBS_STOP_GATE=off` skips the check. It is one check in the combined block and still applies when
  Dibs is unreachable. Only Claude Code has this gate: Codex's `Stop` hook only reports status to
  Sessioneer, and agy and opencode run no stop gate, so they follow rule 930's text.

  **Checkpoint check:** an unfinished status (`Continue in this session:`, `Continue in a different session:`,
  a `Waiting on Andres to run/review/decide:` line, `Waiting on other work:`) of a session holding a Dibs claim blocks once when its last
  successful history-making git call (commit, cherry-pick, revert, am, merge or rebase; git global options, `cd ... &&`
  and env/timeout prefixes allowed) has no Dibs checkpoint after it. A checkpoint is a successful `todo_comment`,
  `todo_release`, `todo_complete` or `todo_revise` MCP call or `todo:*` CLI call, or a `dibs` block with a `note`,
  `append` or `done` line in an assistant message, including the final one. `stop-gate-launch.py --checkpoint` reads
  the transcript and takes the final message on stdin. Not a commit: quoted, echoed or heredoc text, read-only git,
  failed calls, and calls with `--abort`, `--quit`, `--dry-run`, `--help`, `--show-current-patch` or `--no-commit`
  (or `-n` for cherry-pick and revert). Not seen: `sudo git`, `bash -c 'git ...'` and `git pull`. A claim-free session
  (small edits) is not asked. Overrides: a repeated stop (`stop_hook_active`) is not blocked again and gets a
  warning, and `DIBS_STOP_GATE=off` skips it. An unreadable transcript or an unreachable Dibs allows.

  **Plain-text questions:** a reply that ends with `Waiting on Andres to decide:` (or the older `Waiting on Andres:`, still accepted), or whose last paragraph ends in a
  question mark, blocks once unless the current turn called `AskUserQuestion` (`stop-gate-launch.py --asked`
  reads the transcript; an unreadable or missing one allows, and a repeated stop is not blocked again). The
  block tells the agent to ask with the decision brief and then repeat its status line (rule 930).

  **Headless is no excuse:** a tracked reply with a sentence that names the runtime (headless, non-interactive,
  unattended) as why it did not ask, prompt or confirm blocks once, unless the turn called `AskUserQuestion`
  (`no_ask_excuse` in `stop-structure.py`). Quoted text, code and blockquotes do not count. Every session Sessioneer
  launches can ask and block on the prompt.

  **Lesson check:** the first completion status of a session (archive, all done, or continue in a
  different session) asks once whether an error, correction, blocked action or better way
  occurred. The agent searches Dibs for a duplicate, then adds a recurrence comment or files a record
  labelled `lesson` and `draft` (fields in the Dibs guide on lesson records), which is never injected.
  It asks only when the transcript shows work (a file edit, a Dibs claim or completion tool call, or a
  failed tool call), and is added to the combined block when the gate already blocks. A marker per session in
  `$XDG_RUNTIME_DIR/dibs-stop-gate/` (or in `STOP_GATE_STATE_DIR` when set) prevents a second question; if it cannot
  be written, or Dibs is unreachable, nothing is asked. `DIBS_LESSON_PROMPT=off` disables it. A session
  that edits only through shell commands or claims only through a `dibs` block, with no failed call, is
  not asked. The injected question is about 0.8 KB (825 characters). Tests: `tests/test_stop_gate_hook.py`,
  `tests/test_stop_structure.py`.
- **Session tags** (`hooks/session-tags.py`, SessionStart on startup/resume and UserPromptSubmit):
  carries out rule 2302 for a session Sessioneer tracks (`$SESSIONEER_SELF`, else the conversation id).
  SessionStart only starts a detached worker and returns at once, because during a headless launch the
  session's own `sessioneer --show` blocks until the launch finishes. The worker waits until the record
  is readable (`SESSION_TAGS_READY`, default 60 s), gives launch tags a moment to land
  (`SESSION_TAGS_WAIT`, default 3 s), then adds `project <repo>` (from the git common dir, so worktrees
  share the main repo's name) and `worker` when the session name starts with `[worker]`, in one
  `--tag-add`. When the session still has no role tag, or the add fails, it writes a one-line message to
  `$SESSION_TAGS_DIR` (else `$XDG_RUNTIME_DIR/session-tags`, else `/tmp/session-tags-<uid>`) that the next
  UserPromptSubmit delivers once. The directory is used only when it is a real directory you own (it is
  tightened to 0700), and message files are opened without following symlinks, so another account cannot
  plant text in a session's context.
  An untracked session gets nothing. Test: `tests/test_session_tags_hook.py`.
- **Continuation link** (`hooks/continuation-link.py`, UserPromptSubmit): when the prompt names the
  session it continues, tells Claude that Sessioneer archives that source once it is idle and holds no
  claim, and starts a detached worker that runs `sessioneer --replaces SOURCE --session <session_id>
  --json`. The source comes from, first match wins: `/takeover <agent> [profile] <id>` (or the takeover
  skill sentence), a `Source session: NAME [ID] (AGENT)` line, a `Session: <agent> <id>` line, and on the
  first prompt only (marker `<session_id>.seen`) the `Session:` line of a Dibs handoff (the newest
  `Handoff:` comment on a task labelled `handoff`, else that task's body) or of a plan comment
  (`DIBS_SHOW_CMD`). The worker retries every `CONTINUATION_LINK_RETRY_SECONDS` (3) up to
  `CONTINUATION_LINK_RETRY_LIMIT` (60 s) while Sessioneer does not know the session yet; another refusal
  is written to `$CONTINUATION_LINK_DIR` (else `$XDG_RUNTIME_DIR/continuation-link`) and shown once on
  the next prompt, under the same directory and symlink checks as session tags. `SESSIONEER_BIN` picks
  the binary. It never blocks a prompt. Test: `tests/test_continuation_link_hook.py`.
- **Parent notify** (`hooks/parent-notify.py`, Stop and PermissionRequest, last in each list): in a
  session Sessioneer spawned (`SESSIONEER_SELF` set) it runs `sessioneer --child-report turn_end` with
  the turn's status line (rule 1226) from `last_assistant_message`, or `--child-report blocked` with the
  pending question or tool call, as `--detail` (newlines removed, 300 characters). Sessioneer's push-check
  tick turns the report into an "Automatic notice from Sessioneer" message to the parent session
  (Sessioneer `docs/cli.md`, "Automatic notices to the parent"). It needs a Sessioneer with
  `--child-report`: an older CLI reads the arguments as a launch prompt. `SESSIONEER_BIN` picks the
  binary. It prints nothing, times out after 5 seconds and always exits 0. Test:
  `tests/test_parent_notify_hook.py`.
- **Recap gap** (`hooks/recap-gap.py`, UserPromptSubmit): keeps a per-session timestamp under
  `~/.local/state/recap-gap/` (`RECAP_GAP_STATE_DIR` overrides). When a prompt arrives at least
  `RECAP_GAP_MIN` minutes (default 120, `thresholds.conf`) after the previous one, it injects "start your
  reply with a 3-line recap (goal, where we stopped, what is pending)". The first prompt, peer messages
  (`[sessioneer peer:`), task notifications and any prompt starting (after whitespace) with `/` or `<`
  neither trigger nor count, and write no state. State writes are atomic, and an empty state file acts as
  a missing timestamp. A prompt that another hook blocks and the user resubmits counts as the last prompt,
  so that recap is skipped (known limitation). Always exits 0. Test: `tests/test_recap_gap_hook.py`.
- **Decision brief** (`hooks/decision-brief.py`, PreToolUse on AskUserQuestion): denies a question that
  lacks `Decide:`, `Context:`, `Why:` or `Risk:` (`low`, `high` or `irreversible`, optionally followed by
  a note), each at the start of a line, a `(Recommended)` option, or `Next:` in every option description,
  and names what is missing. `If no answer:` is optional. The older `Where:`, `Reversible:` (`yes, low
  stakes`, `yes, high stakes`, `no`) and `No answer:` markers still pass as `Context:`, `Risk:` and
  `If no answer:`. Brevity is enforced too: a brief line over 140 characters, an option description over
  200 or a question over 700 is denied and named (`BRIEF_LINE_MAX`, `BRIEF_OPTION_MAX`, `BRIEF_TOTAL_MAX`
  override the limits for tests). It allows the call after two consecutive
  denials in a session; the count restarts when the last denial is over 30 minutes old (`BRIEF_NOW`
  overrides the clock for tests). A missing or empty `session_id` is never counted and writes no state
  (state is atomic, under `~/.local/state/decision-brief/`, `BRIEF_STATE_DIR` overrides). When every
  question is `Risk: low` and the question text or any option label or description has no
  risky word stem (matched at a word start with any suffix: push, forc, delet, remov, rewrit, rebas, reset,
  send, sent, email, sms, charg, deploy, publish, prod, drop, truncat, wip, overwrit, destroy, kill, merg,
  migrat, purg, revok, credential, secret, token, password, dns, notif, post, upload, pay, release, archiv),
  it denies with an instruction to take the recommended option and log a `Decided by default:` comment.
  A session whose Sessioneer record (`sessioneer --show <session_id> --json`, `SESSIONEER_BIN` overrides
  the binary) carries the `ask me` tag skips that deny and asks normally (opt in per session with
  `sessioneer --tag-add 'ask me'`; the default is auto-answer). A failed lookup counts as auto-answer, and the
  format checks still apply. `BRIEF_ASK_ME=1|0` overrides the lookup for tests.
  Sessioneer draws the brief as a headline, a context line, a recommendation callout and a risk chip.
  Test: `tests/test_decision_brief_hook.py`.
- **Context budget** (`hooks/context-budget.sh`, UserPromptSubmit): reads its numbers from
  `ai/skills/session-flow/thresholds.conf` (the single thresholds file of the `session-flow` skill; the
  `CLAUDE_CTX_BUDGET`, `CLAUDE_CTX_IDLE_MIN` and `CLAUDE_CTX_IDLE_FLOOR` variables override it). Over
  the rotate limit (default 250k) it warns and tells Claude to ask, with the question tool, whether to
  hand off and start a fresh session; after an idle gap (default 60 min) with context over the idle
  floor (default 100k) it blocks the prompt once; re-send to continue. Slash commands always pass through.
  Quota warnings instead follow the authorized automatic handoff procedure, including an early
  checkpoint at WARM_TIGHT.
- **Quota check** (`hooks/quota-check.sh`, PreToolUse on work tools): checks Sessioneer's quota
  decision during a turn, at most once per session per `QUOTA_CHECK_SECONDS` (an environment
  setting, default 30 seconds). Quota pressure advises
  the agent to checkpoint and hand off to a capable model before tools become unavailable.
  It never launches sessions itself; failed or unreadable checks stay nonblocking.
  At PARK it is also the park gate: `hooks/park-gate.py` classifies each call and the hook denies
  new work (Edit, Write, MultiEdit, NotebookEdit, Agent, Task, `todo_claim`, `todo_scaffold_plan`,
  MCP tools outside Dibs, and any Bash command that is not on its read-only list). Read-only Bash,
  `git add`/`git commit`, every `sessioneer` command and the other Dibs tools pass, so the session
  can still checkpoint, hand off and schedule its reset wake. Bash is split quote-aware on `&&`,
  `||`, `;`, `|`, `&` and newlines, and fails closed: command substitution, heredocs, `eval`,
  `bash -c`, `xargs`, `env`, file redirects and unknown commands are denied. The last check's state
  is cached in the per-session marker, so parallel calls and calls between checks are gated too.
  The deny message names `quota-check.sh --lift-park <key>`, which lifts the gate for that session
  until a check leaves PARK; an agent runs it only after Andres approves through the question tool.
  A missing `python3` or a classifier failure lets the call through with a notice.
  Codex and other agents make the same checks through the shared skill without a Claude hook.
- **Rule inject** (`hooks/rule-inject.py`; PreToolUse on Bash, file edits, Agent, the Dibs
  create/revise/claim/complete/release tools; PostToolUse on `todo_claim`; SessionStart;
  UserPromptSubmit): turns an event into trigger keys and injects the rules the key map names. Rules arriving on an allowed tool call include a notice to check that call and earlier work. The
  trigger map is `{key: [rule ids]}` from `ai/rules-triggers.json` and
  `~/.dotfiles-private/ai/rules-triggers.private.json` (generated by `rules-export.py`, `RULE_TRIGGERS`
  overrides, merged by key); a missing or malformed map means no rules. The 28 keys: `git-commit`,
  `git-push`, `git-history` (merge, rebase, worktree, cherry-pick, stash, reset, `commit --amend`),
  `git-add-all` (`git add -A`/`.`, `commit -a`, `checkout .`, `clean`), `test-run` (pest, phpunit,
  `artisan test`, pytest, vitest, jest, `npm test`), `test-file`, `php-tool`, `live-check` (curl,
  `docker compose up|restart`), `live-repo`, `db-cli`, `quota-check`, `agent-launch`, `session-launch`
  (`sessioneer` with `--agent/--model/--effort/--resume`), `peer-send` (`--send`, `--peers`),
  `peer-prompt`, `dibs-create`, `dibs-revise`, `dibs-comment`, `dibs-claim`, `dibs-complete`,
  `dibs-release`, `screenshot`, `schedule` (`at`, `atq`, `sleep` of 100 s or more), `md-edit`,
  `project-doc`, `todo-note` (prompt starts `Todo:` or `next:`), and the private `home-net` and
  `work-creds`, whose regexes live in `~/.dotfiles-private/ai/rule-keys.private.json`
  (`RULE_PRIVATE_KEYS` overrides) and apply to Bash commands and prompts. Rule texts come from the
  exports (`ai/rules.md`, `~/.dotfiles-private/ai/rules.private.md`, `RULE_FILES` overrides). Each rule
  goes in once per context lifetime by id and revision (delivered set under
  `$XDG_RUNTIME_DIR/dibs-rules/`, `RULE_STATE_DIR` overrides; one set per subagent), as context, never
  a denial. Every prompt gets a rule-1226 reminder: in a Sessioneer-tracked session (`SESSIONEER_SELF` set) the compact section template (`## Result` first, non-empty optional sections, `## Status` with session and plan lines before one of the five phrases, or `Format: plain`); otherwise the single status line with the five phrases. A
  `todo_create` or `todo_revise` call whose label names contain a hyphen gets a "Label names use
  spaces, not hyphens" warning on every such call. On each prompt the hook reads the quota
  (`$SESSIONEER_BIN --usage`, profile from `RULE_QUOTA_PROFILE`, else `CLAUDE_CONFIG_DIR` (`~/.claude-work` is `work`), else `personal`; cached 300 s) and, at
  90% or more, adds a rule-728 warning naming the profile once per session and agent. SessionStart on startup tells Claude which profile it is in. A `todo_claim` response that
  carries rule texts marks them delivered, and SessionStart after compact/clear/resume empties the set
  and reminds Claude to pass `contextReset: true`. It is silent and exits 0 whenever the exports are
  missing or the input is malformed.

  **Lesson channel** (`hooks/lessons.py`, imported by the hook): after the rules, the same event
  delivers up to 5 active lessons (`LESSON_CAP`) as `Lessons for this action:` plus one
  `[lesson <id>] <summary>` line each (summary at most 120 characters). A lesson matches when it has
  the label `trigger <key with spaces>` for one of the event's keys (`trigger git commit` for
  `git-commit`); drafts never match. A work line claimed through the Dibs block also delivers the
  lessons labelled with its types (`trigger code`, `trigger live site`); lessons never hold a call. Ranking: lessons whose Dibs group matches a directory in the
  payload's `cwd` first (case and punctuation ignored), then Hits, then Last seen (undated last), then id. A lesson
  is delivered once per context lifetime (`lesson:<id>` line in the same delivered-set file as the
  rules, so the same compact/clear reset and per-subagent sets apply). The hook never calls Dibs: it
  reads `~/.cache/dibs-lessons.json` (`LESSON_CACHE`), written by `ai/scripts/lessons-export.py`
  (Dibs CLI `todo:agent:list` plus `show` per active lesson; `DIBS_CLI` overrides the command). A
  missing cache or one older than `LESSON_TTL` seconds (default 3600) starts that exporter detached
  without waiting (`LESSON_REFRESH_CMD` overrides the command, `LESSON_REFRESH=off` disables it), at
  most once per `LESSON_RETRY` seconds (default 300, marker file `<cache>.refresh`). A failing
  exporter keeps the old cache. A missing or malformed cache means no lessons and the rules still go
  out. Lessons that would push the event's context past 10,000 characters are left out and stay
  undelivered. Measured size: five lessons of 120 characters add about 0.8 KB (803 characters, header
  included) to an event's context (rules for the same event are often larger). Tests: `tests/test_lesson_inject_hook.py`,
  `tests/test_lessons_export.py`. Manual check: put a lesson entry in a temporary `LESSON_CACHE`,
  pipe a PreToolUse Bash `git commit` payload into `hooks/rule-inject.py` with `LESSON_REFRESH=off`.

Laravel projects: on PHP file write Pint (auto-fix) then PHPStan level 6 (report only);
pre-commit Pint (auto-fix, re-stage), PHPStan level 6 (blocks), Rector dry-run (blocks, shows the diff,
never auto-applies), Pest (blocks). OpenCart projects: no automatic hooks; opt in through the
project's own `.claude/project.md`.

### Traefik (`traefik/`)

The opt-in `traefik` section (`./install.sh traefik`) links `~/www/traefik/` to
`traefik/` in the private repo (`$DOTFILES_PRIVATE_ROOT`, default `~/.dotfiles-private`).
The reverse-proxy config for the dev containers lives there, so nothing is tracked here.
Without the private repo the section fails and changes nothing, so the default install
skips it; CI runs without it. Real hosts and routes are infrastructure detail and stay private, along with
the Cloudflare token, the ACME account and the certificate keys.

### Other

- `git/` — `.gitconfig` + bash git-completion script.
- `misc/cron/cronlog.php` — PHP wrapper for logging cron job output.
- `misc/docker/setup-dev-container.sh` — provisions a legacy-PHP Apache/Docker
  dev container.
- `misc/docker/docker-compose.yml.example` — example compose file for the dev
  container.
- `misc/systemd/system-sleep/restart-hypridle` — restarts `hypridle` after
  resume (upstream idle-notifier bug workaround); correctly kills any prior
  instance before relaunching.
- `cd-trigger/` — small PHP router (`router.php`) with its own `Dockerfile`,
  `docker-compose.yml` and `.env.example`.
- `utils/kodi-db/` — Docker-based Kodi media DB puller/updater
  (`pull-and-update.sh`, `update-db.py`). Credentials and the DB host live in a
  gitignored `.env`; copy `.env.example` over and fill it in before running
  either the compose file or the script.

## Removed

An older i3/sway/polybar/rofi/dunst/picom-based desktop setup (untouched since
2022–mid-2025, fully superseded by the Hyprland+waybar config above) has been
removed from the repo, along with a vendored ~100-file Hyprland "brain" preset
framework whose theme-picker (`brain.sh`) wrote to hyprlang `.conf` files the
Lua-based config no longer reads. The one still-functional script from that
tree (`nwg_dock_toggle.sh`) was kept and moved to `hypr/scripts/`.

`vim/` (plain-Vim config) was also removed: git history showed it 3+ years
stale against `nvim/`'s active maintenance, with real abandoned-migration
debris (a half-finished switch away from ALE left contradictory settings
duplicated across two files). Neovim is now the only editor config here.

## Known rough edges

- `backup-tools`/`mysqlbk` and `clone-site` build remote SSH/mysqldump commands
  via unquoted string concatenation rather than arrays — fragile against
  spaces/metacharacters in config values. Low practical risk today (inputs come
  from trusted local `.conf` files, not untrusted input) but a real fragility if
  ever touched; a full fix means restructuring `run_ssh`/`run_ssh_silent` to take
  array args across every call site.

## Security

See [SECURITY.md](SECURITY.md).

## Licence

MIT — see [LICENSE](LICENSE).
