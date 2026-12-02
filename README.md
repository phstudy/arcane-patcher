# arcane-patcher

An open-source patcher for the v29 Android client of a discontinued mobile game. It turns **your own copy** of that
APK and of the game's content set into one of two variants that work with the companion game server (arcane-server).
Each is one APK with everything in it (about 1.85 GB): install it and play, nothing to import or download on the
phone.

| Variant | Command | What it does |
| --- | --- | --- |
| Offline | `build offline` | The game server runs on the phone itself; no network needed. A setup screen picks the game speed and the account before every start. Installs next to the original as `<package>.offline`, label "Offline". |
| Multiplayer | `build multi` | The game loads its files from the APK; a server you join hands out none of them. A setup screen asks for the server at every launch: type its address, scan the QR code of the server's join page, or open its connect link `arcane://connect?url=...`; a server of another client release is refused with a message. Battles against other players go to that server's battle server, so the server must run arcane-server's multiplayer profile with its battle server (see the server's README). Installs as `<package>.multiplayer`, label "Multiplayer". |

The patcher runs on your machine, on the APK you supply, and writes the result there; it distributes no APK and no
file of the game's client (see Legal for exactly what a patch file holds). Every variant keeps the APK's own
launcher icon.

Both variants reach their game server and nothing else (measured on the device: the app's sockets, from the setup
screen through login and the home screen; before, about 20 other addresses in four minutes):

- Every call in the game's code that opens a connection or looks up a host gets a check in front of it: any host
  but the game server (the phone itself for the offline variant, the chosen server for the multiplayer one) fails at
  once, as without network, so the ad, analytics, attribution, crash reporting and push SDKs give up without waiting
  for a timeout. Web views load from the network only for a page of the game server (the News page). A provider
  created first in the app's process puts the same check in front of every other web connection of the process.
- The requests of the publisher's SDK are answered on the phone with what its services answer today: the login waits
  for the account's deletion status (answered "no deletion record"), and the in-game Settings screen no longer waits
  up to a minute for the publisher's email service before it shows its EMAIL button.
- Settings > EMAIL works with the game server, which is the email verification service now (arcane-server sends the
  PIN by email or to the in-game inbox): the SDK's verification requests (the PIN check, the status) go to the game
  server with the same path and query, and so does its PIN request, which the SDK sent as a marketing event. Both
  variants send them to their loopback address (the offline server, or the multiplayer proxy, which forwards them to
  the chosen server).
- The SDKs' own switches for what runs outside the app (analytics, advertising id, crash reports, push) are off in
  the manifest, and Unity's analytics and crash reports are off in the game's player settings.

## Download

Take the zip for your computer from the releases page and unzip it. Its folder holds the program, the release's patch
file `arcane-patch-<version>.zip` next to it (leave it zipped and in the same folder) and the third-party notices;
nothing else needs to be installed (no Python, Android SDK, apktool or Java):

| Computer | Download |
| --- | --- |
| Windows (64-bit) | `arcane-patcher-windows-x64.zip` |
| macOS (Apple silicon / Intel) | `arcane-patcher-macos-arm64.zip` / `arcane-patcher-macos-x64.zip` |
| Linux (x86-64) | `arcane-patcher-linux-x64.zip` |

On macOS the program is `arcane-patcher.app`, signed and notarized: macOS asks once whether to open an app from
the internet (Open), and it carries the release's patch file inside. Its command line is
`arcane-patcher.app/Contents/MacOS/arcane-patcher`. On Windows, SmartScreen may ask first: More info > Run anyway.

Started without arguments (for example by a double-click) it opens a small window: choose the variant, your APK,
where to write the result and your keystore (or create one), check the requirements, build. The window is only a
helper: it fills in the command line's options and runs it, and everything it does can be done on the command line.

## Patch files

The program is a generic applier; what a build changes comes from a **patch file**, `arcane-patch-<version>.zip`,
published with each release. It holds, per supported client build (the game library's ELF build-id), the edits:
byte edits (the project's own new bytes, each site's current bytes identified by their length and a hash) and code
edits of the game's dex files (the project's own instructions inserted at a call or replacing a method, each dex file
and each site identified by its length and a hash); every file and site is checked before anything is written, and an
APK that differs is refused; the
variants (package suffix, label, minimum Android version, the manifest components they add); the hashes of the
client release's content set (the build checks your content set against them); the prebuilt setup screens and
offline runtime parts with their third-party notices (`kit/NOTICES.txt`, also written into every built APK as
`assets/arcane_notices/THIRD_PARTY_NOTICES.txt`); the server release the offline variant embeds; and where its
source is (repository, tag and commit). A new release usually needs only a new patch file, not a new program.

- **Which one is used**: `--patch FILE` (the window's "Patch file" row), else the newest `arcane-patch-*.zip` next to
  the program or in your data folder (`%APPDATA%\arcane-patcher`, `~/Library/Application Support/arcane-patcher`,
  `~/.local/share/arcane-patcher`).
- **Signed**: release patch files are signed by the project's release key (Ed25519), which the program knows. A
  patch file that is unsigned, signed with another key, or changed after signing is unofficial: it is refused unless
  you pass `--allow-unofficial` (the window's "Allow unofficial patch files"), and then used with a warning. Only
  allow one whose source you trust: a patch file adds code to your app. A damaged file (contents not matching its
  list) is always refused.
- `doctor` shows the patch file found, its signature, its version, whether it is compatible with this program, and,
  with `--apk`, whether it has rules for your APK's build-id and every rule applies.

## What you need

- **Your v29 APK**: the v29.0 client (build 1587910), taken from your own install. With the phone on USB (developer
  options, USB debugging):

  ```sh
  adb shell pm list packages            # find the game's package
  adb shell pm path PACKAGE             # its base.apk and split_*.apk
  adb pull /data/app/.../base.apk       # each path the line above printed
  adb pull /data/app/.../split_config.arm64_v8a.apk
  zip game-v29.zip base.apk split_*.apk # one bundle file (or give a single APK as it is)
  ```

  The patcher reads a single APK or a split bundle (a zip holding `base.apk` and `split_*.apk`; the `.apkm` and
  `.xapk` formats are such zips). Only the arm64 build is patched; a single APK's 32-bit libraries are left out. The
  patcher checks the game library's ELF build-id against the patch file's rules and refuses a build it has no rules
  for, naming its build-id, before it writes anything.
- **The game's content set** (asset bundles, gamedata, localization), which the game's APK does not hold: the files
  your own install downloaded (its folder under `Android/data/`, which `adb pull` copies), as the content zip the
  server repository writes, or a folder laid out the same way (see "The content set" below). The build puts it into
  the APK and checks it first: it must be the release the patch file serves.
- **A phone with Android 7.0 or newer** and a 64-bit ARM processor (arm64), for both variants, or an x86_64 PC
  emulator that runs ARM apps (for example BlueStacks). The game is the arm64 build either way; the offline variant's
  server, a separate program the game starts, comes in the APK for arm64 and for x86_64 (an emulator's ARM translation
  covers the game but not that program), and the app picks the one for the device's CPU itself.
- **A signing keystore of your own** (see Signing); the patcher can create one.
- **The patch file** of the release (see Patch files).
- **Network on the first build** of the offline variant: the patch file's pinned downloads (CPython for Android for each
  server CPU, the server's Python packages) are checked against their sha256 and cached (in your user cache folder, or
  `ARCANE_CACHE`).

`arcane-patcher doctor` (and the window's "Check requirements") lists each of these for the options you give,
says which are missing and how to get them; `build` runs the same checks first and stops before writing anything.

## Usage

```sh
export ARCANE_KS_PASS='your keystore password'
arcane-patcher keystore new --out my.keystore --ks-alias me       # once (asks for the password if it is not set)

arcane-patcher doctor offline --apk game-v29.apk --content arcane-content-v29.zip --keystore my.keystore --ks-alias me

# offline: the server inside the APK
arcane-patcher build offline --apk game-v29.apk --content arcane-content-v29.zip --out out/offline.apk \
    --keystore my.keystore --ks-alias me

# multiplayer: the server is chosen on the phone; a split bundle gives a directory of splits
arcane-patcher build multi --apk game-v29.apkm --content arcane-content-v29.zip --out out/multiplayer \
    --keystore my.keystore --ks-alias me
adb install-multiple out/multiplayer/*.apk
```

From a source checkout, run it as `uv run arcane-patcher ...` (see Development).

Options:

| Option | Meaning |
| --- | --- |
| `--content PATH` | required: your content set (the content zip, or a folder holding `content/<release>/`), built into the APK |
| `--patch FILE` | the patch file (default: the newest found, see Patch files) |
| `--allow-unofficial` | accept a patch file not signed by the project's release key (with a warning) |
| `--label TEXT` | the launcher label (default "Offline", "Multiplayer") |
| `--package NAME` | install under this package name |
| `--version-code N` | android:versionCode (default below) |
| `--emulator-zip PATH` / `--server-dir PATH` | offline only, for development: a server release zip, or a server checkout, instead of the patch file's |
| `--log-level LEVEL` | the client's default log level (e.g. `debug`) |

The other switches are listed by `arcane-patcher build --help`.

The client changes that are on by default, each with a `--no-...` switch to keep the original behaviour:
`--guest-login` (log in as a guest, no sign-in popup), `--ad-rewards` (rewarded-video placements grant their reward
without a video), `--skip-rate-prompt` (no store-rating popup), `--store-timers` (timed store cards count down),
`--redeem-code` (Settings shows its REDEEM CODE row, which the client hid on a remote switch of a service that no
longer answers; the server takes the codes), `--skip-consent` (the first-launch consent dialog answers without being
shown).

No real money changes hands: the server refuses purchases with real money and offers packs that were once sold for
real money for in-game gems instead.

The offline variant runs battles against other players locally, like campaign battles (there is no battle server on
the phone); the multiplayer variant keeps them on the server's battle server.

## Signing

Every build is signed with a key you own; the repository holds no keys. Create one once and keep it safe (the
window's "Create…" button does the same):

```sh
arcane-patcher keystore new --out my.keystore --ks-alias me
```

A keystore made by Android Studio or `keytool` (PKCS12 or JKS) works as well. Builds are signed with APK Signature
Scheme v2, plus a v1 (JAR) signature when the variant still installs on Android before 7.0.

Pass it with `--keystore` and `--ks-alias`; the password comes from the environment variable `ARCANE_KS_PASS`
(for Android's debug keystore, alias `androiddebugkey`, it defaults to `android`). Android installs an update only
when it is signed with the same key and has the same package as the installed app: a build signed with another key,
or under another package, must be installed as a new app (export your account from the offline setup screen first).

## versionCode

Each build's `android:versionCode` comes from the patch file's version: `2100000000 + major * 1000000 + minor * 1000 +
patch` (version 1.2.3 gives 2101002003). A build made with a newer patch file installs over an older one as an update
and keeps its data; rebuilding with the same patch file gives the same code (install it with `adb install -r`). The
codes are above the date-based ones of earlier patcher builds. `versionName` stays the game's (29.0).

## The content set

Both variants carry the game's content set in the APK. Give it with `--content`: the content zip, or a folder laid out
the same way (the server's data layout):

```
content/v29/asset_bundle_metadata.json
content/v29/assets/...                      the asset bundles
content/v29/gamedata/gamedata-static.bin
content/v29/gamedata/gamedata-static.json
content/v29/localization/...                the Loc_*.txt files
```

The server repository writes the zip from a content set you have imported and verified there:
`uv run python tools/data_zip.py --out FILE` (run in the server repository). The build checks it before writing
anything: the release the patch file serves (the sha256 of its bundle list and gamedata), every bundle of its list
with its listed size, and the English localization.

In the APK the bundles are stored (not compressed: they are compressed already) under `assets/bundles/`, where the
game loads the bundles that come with the app, with the set's bundle manifest as the list of them; the game loads
every bundle from there and downloads and caches none. The other files (bundle list, gamedata, localization) are
compressed under `assets/arcane_content/`: the offline variant's server reads the set from the installed APK, the
multiplayer variant answers the game's other downloads from it, and the server you join only sends its changes to
the gamedata (season times, its News page address). A build is at most 4 GiB (a larger APK's signature is not
accepted by Android).

An update installs the whole APK again (about 1.85 GB, with the phone briefly needing room for both the old and the
new one). Installing over a build of an earlier patcher that imported the content set on the phone removes that
imported copy and the game's old download cache on the first start, and keeps the accounts.

## The offline variant's server

The offline variant embeds the release of arcane-server in the patch file (`server/<name>.zip`): the zip holds
`src/arcane_server/`, `content/` and `proto/`, the server's own layout. A release's patch file packs the server
release pinned in `emulator.lock` (`version`, `url`, `sha256`; refused when its sha256 differs from the pin). Until
the first server release is pinned, patch files hold no server and the offline build needs `--emulator-zip PATH` or
`--server-dir PATH`.

On the phone the server starts as `python -m arcane_server`, reads the content set from the installed APK, checks it on
its first start, and
keeps its database inside the app. The offline News page shows its items without images: the art is extracted from
the asset bundles only on a hosted server, not on the phone.

## Development

```sh
uv sync
uv run python -m arcane_patcher.kitbuild   # the kit: needs the Android SDK, NDK 27.3.13750724, a JDK 17+
uv run python -m arcane_patcher.release --version 0.3.0 --unsigned   # dist/arcane-patch-0.3.0.zip (development)
uv run pytest                              # tests needing the real APK run when ARCANE_TEST_APK names it
# ARCANE_SERVER_REPO=PATH (or the server checkout next to this one, named arcane-server): the gamedata delta is
# also checked against the server's own implementation
uv run python tools/public_text.py         # the public-text check (also a git hook: git config core.hooksPath .githooks)
```

What a patch file holds is made from:

- `patchdata/rules/<build-id>.json`: the edits per client build, written by the maintainer tool
  `uv run python -m arcane_patcher.rulesgen --apk YOUR.apk` from the patch definitions in `rulesgen.py` (the dex
  edits need the APK, so the rules are committed rather than made in CI); a test checks that the committed rules are
  what it writes for the v29 APK and that applying them gives the same bytes as the definitions. The dex code edits
  are applied by `dexrewrite.py`, a dex reader / writer in Python (no Java on the user's machine): it adds the ids the
  new code refers to, renumbers every reference, moves branches, try ranges and line tables with the inserted
  instructions and writes the file again; a test checks that every dex of the client, written without edits, comes
  out byte for byte the same, and that with the rules every method means what it meant apart from the edits.
  `rulesgen` refuses an APK whose set of packages with network calls (`NET_SDKS`), whose publisher SDK request
  methods or whose email verification calls (the request method and the email event method) differ from what the
  rules were checked with on a device;
- `patchdata/variants.json`, `patchdata/manifest/*.xml` (the components each variant adds to the manifest, with
  `{package}` and `{game_activity}` filled in at build time), `patchdata/runtime.json` (the offline runtime's pinned
  downloads), `patchdata/content.json` (the client release's content set: its name and file hashes);
- the kit (`src/arcane_patcher/kit/`, not in git): the setup screens' dex files, the offline variant's interpreter
  executable and lz4 / protobuf built for Android, once per server CPU (`arm64/`, `x86_64/`), and their third-party notices (`NOTICES.txt`, from the pinned
  sources and `src/arcane_patcher/android/licenses/`). Only building the kit needs Android's tools; `release`
  refuses a kit not made from the sources next to it.

`release` signs with the Ed25519 private key in `--key PEM` or the environment variable `ARCANE_PATCH_SIGNING_KEY`
(the PEM text); `--unsigned` makes a development file, which the program uses only with `--allow-unofficial`. The
release is made by `.github/workflows/release.yml` on a `v<version>` tag: the kit and the signed patch file once
(the key from the repository secret `ARCANE_PATCH_SIGNING_KEY`; a manual run makes an unsigned one), then
`pyinstaller packaging/arcane-patcher.spec` on CPython 3.14 for each platform from the locked environment (`uv sync
--locked --group release`), with the executable's third-party notices (`packaging/notices.py`, also shown by
`arcane-patcher notices` and attached as `THIRD_PARTY_NOTICES-<platform>.txt`), smoke-tested with the patch file next
to it; all are attached to the release.

## Legal

- This project is not affiliated with, endorsed or sponsored by the game's developer, its publisher or the owners of
  its characters. All trademarks and game content belong to their owners.
- The program, its releases and its patch files contain no file of the game's client: a patch file holds the
  project's own code and data (byte edits that identify the bytes they replace by length and hash, code edits that
  identify the dex files and sites they change the same way, manifest edits,
  the setup screens, the third-party runtime parts listed in its notices) and the server release the offline
  variant embeds. That server release's `content/` is the server project's server-side data, which the client
  cannot provide (campaign waves, battle setups, event, raid, tower, store and reward definitions describing how the
  discontinued service ran), as that project's README describes; it holds none of the client's files.
- Build only from a copy of the game you obtained lawfully and installed yourself, for your own use. Do not share
  built APKs, the content set or the game data zip.
- No real money changes hands: the server refuses purchases with real money and offers packs that were once sold
  for real money for in-game gems instead.

## License

Copyright (C) the arcane-patcher contributors. GNU General Public License v3.0 only (see LICENSE). What a build
writes into the client (the Android setup screens and runtime in `src/arcane_patcher/android/`, the byte edits and
the code that generates and applies them: `rulesgen.py`, `dexpatch.py`, `dexrewrite.py`, `patchdata/rules/`, and the
manifest and configuration edits: `patch.py`, `patchdata/manifest/`) carries an additional permission under GPL section 7 for linking or
combining it with the game client it is applied to (`LICENSES/AdditionRef-arcane-client-linking.txt`, SPDX
`GPL-3.0-only WITH AdditionRef-arcane-client-linking`); it grants no rights to that client. Third-party code: see
`arcane-patcher notices`, `kit/NOTICES.txt` in a patch file and `assets/arcane_notices/THIRD_PARTY_NOTICES.txt` in a
built APK.
