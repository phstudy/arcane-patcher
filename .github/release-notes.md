<!-- The draft release's text (release.yml body_path). Before publishing: what's new above this comment, and the
sha256 below: the standard builds' (see the header of release.yml) and the Android app's (SHA256SUMS.txt, the line of
arcane-patcher-android-<version>.apk). Keep the community line. -->

| Build | sha256 |
| --- | --- |
| offline | `<sha256>` |
| multi | `<sha256>` |
| Android app (`arcane-patcher-android-<version>.apk`) | `<sha256>` |

The Android app builds the same standard APKs on the phone: see Building on the phone in the README. It is signed with
the community key: install it only from this page, after comparing its sha256. **Experimental**: it has been checked on
an emulator only, not yet on a phone. If something goes wrong on your phone, please report it:
https://github.com/phstudy/arcane-patcher/issues

Offline builds check for a newer server each time their setup screen opens and update it without a new APK; without
network they start as they are. See Server updates in the README.

Questions and help: [the community Discord](https://discord.gg/KCTzcPcZcz).
