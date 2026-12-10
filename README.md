[![Built for Omarchy](https://raw.githubusercontent.com/tcballard/omarchy-badges/85f859029e236e784e7b05ada6dbe73506d07a91/badges/v1/built-for-omarchy.svg)](https://github.com/tcballard/omarchy-badges)

# Omarchy Config Sync (`gladimdim.config-sync`)

A status-bar plugin to seamlessly sync all your Omarchy configurations, shortcuts, themes, and plugins between your machines using a private Git repository.

<p align="center">
  <img src="screenshot.png" alt="Overview dashboard" width="270">
  &nbsp;
  <img src="screenshot-changes.png" alt="Review and cherry-pick changes" width="270">
  &nbsp;
  <img src="screenshot-configs.png" alt="Tracked configs by category" width="270">
</p>

**New here?** Follow the [first-time setup guide](GETTING-STARTED.md): create an empty **private** GitHub repo, paste its URL into the tray icon, review this machine, then **Seed repo**. Keep that repo private so shortcuts, hooks, and scripts are not public.

Click the cloud-sync tray icon, paste the git URL of your config repo, preview what would land on this machine, then **Apply**. When you add a shortcut or plugin locally, open the panel again and **Publish** to send it to the next machine.

When there is drift, **Review Changes** opens a checklist: incoming vs local **shortcuts** (individual keybindings), **plugins** (whole plugin), the **selected theme**, and other config files. Uncheck anything you do not want. Apply and Publish only touch the checked items. Applying a theme runs `omarchy theme set` on this machine.

## Features

- **Tray icon** in the Omarchy bar, with a badge when this machine and the repo have drifted.
- **Link a repo** by HTTPS, SSH, `owner/repo` shorthand, or a local git path (for example `~/Github/omarchy-config`).
- **Validates** that the clone is really an Omarchy config tree (`hypr/` plus `omarchy/shell.json`, `plugins/`, or `apply.sh`).
- **Preview before apply**: shortcuts from `hypr/bindings.lua`, plugins with versions, bar layout, hooks, helper scripts, and terminal configs.
- **Apply** copies repo → this machine (timestamped backup under `~/.config/omarchy-backup.<timestamp>/`), reloads Hyprland, and rescans the shell. The Config Sync widget itself is preserved in the bar even if the incoming `shell.json` does not list it.
- **Publish** copies this machine → repo, commits, and pushes so the next machine can Apply.
- **Drift detection** on open (and every 10 minutes): local-only edits, incoming remote files, both-changed files, and git merge conflicts.
- **Three-way merge**: when both machines edited the same config file, Config Sync compares each side with the version they last synced. A file that already contains the other side's edits is a plain one-way change. Otherwise the row offers **Merge**, which keeps both sides' edits: line by line for text files, key by key for `shell.json`. Where both changed the same lines or key, Merge keeps this machine's and the row says which. Merge is picked for you only when nothing overlaps. Apply writes the merge here, Publish writes it to the repo, and the other button finishes the job.
- **Conflict handling**: per-file Keep local / Take repo when a merge is not possible (the selected theme, plugins, or no common version in the repo's history); Keep local / Take incoming for git merge conflicts. Display layout (`hypr/monitors.lua`) stays on this machine unless you opt in.

## Install

```bash
omarchy plugin add https://github.com/gladimdim/omarchy-config-sync-plugin --enable --yes
```

From a local checkout:

```bash
omarchy plugin add /home/$USER/Github/omarchy-config-sync-plugin --enable --yes
```

Place it next to the tray:

```bash
omarchy plugin enable gladimdim.config-sync --section right
```

## First machine vs next machine

| | First machine | Next machine |
| --- | --- | --- |
| GitHub repo | Create **empty + Private** (see [GETTING-STARTED.md](GETTING-STARTED.md)) | Same URL |
| After Connect | Tabs show **this machine** | Tabs show **the repo** |
| Primary button | **Seed repo** (first push) | **Apply** (backup, then copy onto the machine) |

## Daily flow

1. **New machine** — click the icon, paste `https://github.com/<you>/omarchy-config.git` (or the local clone). Review Shortcuts / Plugins / Configs. Press **Apply**.
2. **You changed this machine** — open the panel. A badge and the Changes tab list local edits (new keybinding, plugin, …). Press **Publish** to commit and push.
3. **The other machine published** — a badge appears. Open the panel, review incoming files, press **Apply**.
4. **Both changed the same file** — Changes → Both changed → **Keep local** or **Take repo** per file, then Apply and/or Publish.
5. **Git diverged** (two machines pushed without pulling) — **Pull**, resolve any unmerged paths, then continue.

State lives in `~/.local/share/omarchy-config-sync/` so applying `shell.json` does not unlink the repo. Removing the plugin (`omarchy plugin remove gladimdim.config-sync`) forgets that state: a reinstall starts unlinked. **Unlink** in the panel does the same without deleting the plugin. A clone you pointed at in-place (for example `~/Github/omarchy-config`) is never deleted.

## What is synced

| Repo path | On this machine |
| --- | --- |
| `hypr/*.lua`, `hypr/*.conf` | `~/.config/hypr/` |
| `omarchy/shell.json` | `~/.config/omarchy/shell.json` |
| `omarchy/theme.name` | Selected theme (`omarchy theme set`); every custom overlay under `omarchy/themes/<slug>/`, not only the selected one (wallpapers, previews and videos included) |
| `omarchy/backgrounds/` | Your own wallpapers under `~/.config/omarchy/backgrounds/` (files up to 95 MB) |
| `omarchy/{branding,extensions,hooks,agents,themed}/` | same under `~/.config/omarchy/` (`themed/` holds your `omarchy-theme-set-templates` overrides, e.g. a DbGate theme template) |
| `plugins.json` | Plugins installed with git (`omarchy plugin add`): id, version, commit, and source URL. Never copied as files; see below. |
| `plugins/*` | `~/.config/omarchy/plugins/` for plugins that are **not** git checkouts, file by file (skips this plugin; shebang/ELF helpers keep the execute bit) |
| `bin/*` | `~/.local/bin/` (scripts already in the repo, plus local helpers named by bindings, hooks, or plugins) |
| `terminals/alacritty.toml` etc. | matching terminal config files |
| `browser/mimeapps.list` | `~/.config/mimeapps.list` (default browser and default apps) |
| `browser/helium-browser-flags.conf` | `~/.config/helium-browser-flags.conf` (Omarchy bundled extensions for Helium) |
| `browser/helium/NativeMessagingHosts/*.json` | `~/.config/net.imput.helium/NativeMessagingHosts/` |
| `browser/helium/external-extensions/*` | `~/.config/net.imput.helium/External Extensions/` (store extension CRX + manifests) |

**Publish** only stages the paths in this table. Anything else you keep in the clone — a note, a tool's cache folder — stays untracked.

### Browser setup (Helium)

The **Browser** category syncs the small files that make Helium the default browser with Omarchy's bundled extensions: `mimeapps.list`, Helium's flags file, and the two Omarchy native messaging hosts. The Helium binary itself is not installed by Config Sync, so install it on each machine first.

It also carries the store extension set as signed Chrome Web Store CRX files plus `external_crx` manifests under `browser/helium/external-extensions/`. Helium copies them into its profile and installs them on the next start, so the extension set matches across machines without the Web Store UI. This is the set only: extension settings, logins, cookies, history, and extension storage stay machine-local. The bundle is opt-in because it contains executable extension code. CRX files are version-pinned; refresh them from the Web Store and publish again for newer versions.

The Helium profile stays machine-local — history, cookies, passwords, downloads, and extension storage are never copied. The `helium-browser-sync` post-update hook lives under `omarchy/hooks/` and is enabled separately in the Hooks category; it keeps the extension list current after `omarchy update`.

Leftovers from a save, a copy, or an editor — `*.bak`, `*.bak.1`, `*.bak-old`, `*.backup`, `*.orig`, `*.old`, `*~`, `*.swp`, `*.swo` — are skipped.

### Git-installed plugins

A plugin folder with a `.git` checkout is never copied in either direction, so Apply cannot downgrade it or leave `omarchy plugin update` refusing to fast-forward. Instead, Publish records it in `plugins.json` (credentials are stripped from the source URL), and on the other machine the Changes tab shows:

- **Install** when a listed plugin is missing. It opens Omarchy's own plugin installer (`omarchy plugin add <source>`) in a floating terminal, so you see Omarchy's warning and confirm there.
- **Update** when the repo lists a newer version or a commit this checkout has not seen. It opens `omarchy plugin update <id>`, which pulls the plugin's upstream, not the repo.
- An outgoing row when this machine is ahead, or when you uninstalled a listed plugin (unticked by default).

To let each machine update its plugins on its own, set this in the repo's `.omarchy-config.json`:

```json
{ "plugin_list": { "track_versions": false } }
```

`plugins.json` then records only id, name, and source. Publish leaves out version and commit (and drops any already in the file), and a version or commit difference between machines no longer shows up as Update or as an outgoing row. Install, uninstall, and source changes still show up.

Repos that already hold copied files for a git plugin under `plugins/<id>/` stop applying them. Publishing that plugin's list entry removes the copy from the repo. Plugins without `.git` (your own, or a clone of a built-in) keep syncing file by file.

Machine-local files are **not** applied unless you enable **Include machine-local files**:

- `hypr/monitors.lua` (display layout)
- Extra paths listed in `.omarchy-config.json` under `machine_local`

Per-machine Hyprland overlays (`*.local.lua`, `local.conf`, `input.local.lua`, …) are ignored entirely so they never show up as Incoming. Plugin files such as `Local.qml` are still synced. Night-light (`hypr/hyprsunset.conf`) stays portable.

Shortcuts merge three ways. Config Sync remembers the shortcuts both sides last agreed on, so a bind you delete here shows up as **Removed here** (outgoing), not as "new in repo" waiting to come back. A bind another machine deleted shows up as **Removed in repo**. Deletes are never ticked for you. Publishing or applying one removes the `hl.unbind` / `o.bind` pair for that key. A bind whose body spans several lines is never removed line by line.

Keycode copies such as `SUPER + code:54` next to `SUPER + C` (Omarchy's default or your own) fire together on one press. Omarchy resolves binds against the first, Latin layout, so the copy runs a second time on every layout. Those rows say which bind they duplicate and stay unticked. So does an incoming `hl.unbind` that only works on the other machine because a keycode copy took over the key there.

Shortcut cherry-pick copies one `o.bind` / `o.rebind` / `hl.unbind` line at a time. A command that is a string, a number, `os.getenv(...)`, or `hl.dsp.*` is portable. If the command only works because of a `local` defined elsewhere in `bindings.lua` (a helper function, an undefined name, …), that shortcut is listed with a skip reason and is **not** copied — applying it would abort Hyprland's `require("hypr.bindings")` on the other machine. Path locals such as `local snap = os.getenv("HOME") .. "/.local/bin/hypr-quarter-snap"` are inlined into a self-contained command when publishing. Helper scripts those bindings, hooks, or plugins reference are offered under **Helper scripts** (the rest of `~/.local/bin` is left alone). Apply restores the execute bit on plugin shebang scripts and ELF binaries (`radio-fetch`, `scripts/audio-*`, …) so Qt/QML `Process` can start them. Theme scripts still land non-executable.

## Keyboard

| Key | Action |
| --- | --- |
| Left click | Toggle panel |
| Right click | Refresh + fetch |
| `1`–`5` or `←` `→` | Switch tabs |
| `r` | Refresh |
| `c` | Review Changes (cherry-pick) |
| `a` | Apply selected |
| `p` | Publish selected |
| `Esc` | Close |

## Dependencies

Shipped on Omarchy: `python3`, `git`. SSH or a git credential helper is required to clone/push private GitHub repos. The helper never prompts for a password (that would freeze the bar); it fails with a message instead.

## Development

```bash
python3 -m unittest tests.test_config_sync -v
omarchy plugin validate .
```

Starter guide for end users: [GETTING-STARTED.md](GETTING-STARTED.md).

After tagging a new release, re-verify the marketplace listing for the exact new commit. See [AGENTS.md](AGENTS.md).

## License

MIT © 2026 Dmytro Gladkyi

## System and user files (`scripts/system_sync.py`)

Config outside Omarchy's own tree is synced by `scripts/system_sync.py`, a separate
command so the Panel flow stays unchanged. Use a **private** repo for it: the files
can name internal hosts, addresses and domains. The repo holds:

- `system/manifest.json`: `files` (root paths under `/etc`, `/usr/local/bin`,
  `/usr/local/sbin`), `user_files` (paths under `~/`), each with a `mode`, plus the
  systemd units to `enable`/`restart` for root (`enable`, `restart`) and for the
  user session (`user_enable`, `user_restart`).
- `system/<path without />` for root files, `home/<path after ~/>` for user files.

```bash
S=~/Github/omarchy-config-sync-plugin/scripts/system_sync.py
R=~/Github/omarchy-sync                              # the private repo clone
python3 $S --repo $R status                          # same / differs / incoming / outgoing / missing
python3 $S --repo $R add /etc/systemd/resolved.conf.d/fallback-dns.conf
python3 $S --repo $R add ~/.local/bin/wayvnc-autowake
python3 $S --repo $R add-dir ~/.config/nvim          # every file under a ~/ folder
python3 $S --repo $R publish --dry-run               # read this machine, copy into the repo
python3 $S --repo $R publish                         # commit and push
python3 $S --repo $R apply --dry-run                 # show what would change, run nothing
python3 $S --repo $R apply                           # pull, write, enable units
```

Without `--repo`, the linked repo from the Panel is used.

Refused, always: root-only material (`/etc/openfortivpn/`, SSH host keys, gnupg,
shadow, sudoers) and user credentials (`~/.ssh/`, `~/.gnupg/`, `~/.aws/`,
`~/.kube/`, `~/.netrc`, `~/.config/openfortivpn/`, `~/.config/gh/`,
`~/.config/rclone/`, `*.pem`, `*.key`, `id_*`). Any file that contains `password=`,
`secret=`, `token=` or a private key is refused on publish and on apply.

Root files are written by a privileged step, tried in this order:

1. `sudo -n`, when it works without a password.
2. `pkexec`, when a polkit agent answers (a password dialog).
3. Omarchy's floating terminal, where sudo asks for the password.

If the agent is missing (for example in Omarchy Tiny, where the shell provides it),
the step falls through to the terminal. Cancelling the dialog stops the step with
nothing changed. Contents travel base64-encoded inside the root script, so the root
step never reads a file that could still change. User files are written directly,
then `systemctl --user` enables the units listed in `user_enable`.

Set `OMARCHY_CONFIG_SYNC_SYSTEM_ROOT` to a directory to rehearse apply without root.
