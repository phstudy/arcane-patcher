# Security policy

## Supported versions

Only the latest release of arcane-patcher gets security fixes. Please check that the problem still happens with the
latest release (or the default branch) before you report it.

## The community signing key is public on purpose

Standard builds are signed with the community key in this repository (`src/arcane_patcher/community_key.pem`,
certificate sha256 `9cbd2b8f8e65d6b1ea27467fad33b73aa28a583c6d852865f90613ce2f6ba9d3`). It is deliberately public,
so that builds made by different people install over each other as updates. It is not a secret and its being public
is not a vulnerability; please do not report it.

What follows from it:

- A signature with the community key proves nothing about who made an APK or what it contains: anyone can sign any
  APK with it. The published sha256 of a release's standard builds, or `arcane-patcher verify APK`, tells whether an
  APK is a standard build.
- Any APK signed with it can install over an app built with it and read that app's data (its accounts). Install
  only APKs you built yourself or checked with the published sha256 or `verify`.
- The Android app that builds on the phone is signed with the community key too: its signature does not say who made
  it; the sha256 published with the release does. Anyone can sign an APK under the app's package name with this key
  and install it over the app, and it keeps the permission to install apps the player gave the app. Download the app
  only from the releases page and compare its sha256 before installing it.
- The key never changes: a new key would make every installed build refuse the next update.
- Patch files are signed with a different key, the project's Ed25519 release key, which is not in the repository;
  only that signature makes a patch file official.

An advanced build may be signed with your own key instead; then it and a standard build cannot update each other.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately with the form on the repository's
Security tab: [Report a vulnerability](https://github.com/phstudy/arcane-patcher/security). Only the maintainers can read the report.

Please include:

- the version (release or commit) and how you run it,
- what an attacker can do, and what they need first (for example, network access to a hosted server),
- the steps to reproduce it, or a proof of concept.

This is a volunteer project, so there is no fixed response time. We will confirm the report, keep you informed
about the fix, and credit you in the release notes unless you ask us not to.
