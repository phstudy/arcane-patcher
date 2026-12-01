# Contributing to arcane-patcher

Thanks for helping! Bug reports, fixes and improvements are all welcome.

## Before you start

- **Bugs:** open an issue with the bug report form. Please include the version; without one we may not be able to
  reproduce the problem.
- **Larger changes:** open an issue first, so we can agree on the approach before you spend time on it.
- **Security problems:** do not open a public issue; see [SECURITY.md](SECURITY.md).
- Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Rules every change must follow

- **No game files.** The repository and its releases contain no files from the game's client: no asset bundles,
  game data, text, images or sounds, not even as test fixtures. Tests build the small synthetic data they need.
- **Public text.** Code, comments, documentation and commit messages do not name the original game or its publisher,
  and do not name players. `tools/public_text.py` checks this, and the git hooks run it on every
  commit.
- **Tests never depend on the real date or time.** Use a fixed clock, so results do not change with the day they run.
- **Tests come with the change.** A fix comes with a test that failed before it. A new behaviour comes with tests
  that cover it.

## Development

```sh
uv sync
uv run pytest                       # tests needing the real APK run when ARCANE_TEST_APK names it
uv run python tools/public_text.py  # nothing printed = clean
git config core.hooksPath .githooks # runs the public-text check on every commit
```

Building the kit needs the Android SDK, NDK and a JDK; the README's Development section lists the versions.

## Pull requests

- Keep each pull request to one topic, and explain in its description what it changes and why.
- Make sure the tests and the public-text check pass.
- Describe user-visible behaviour in plain words; screenshots help for anything on screen.

## License

arcane-patcher is licensed under the GNU General Public License v3.0 only (see `LICENSE`). By contributing, you agree
that your contribution is licensed under the same license.
