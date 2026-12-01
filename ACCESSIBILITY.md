# Accessibility

arcane-patcher is a command-line program. It reads your APK and writes the patched app, and its output is plain
text. Its documentation is plain Markdown that works with screen readers and text-only browsers.

The patched app keeps the original game's design: it is played by touch on a moving 3D scene, uses colour and
sound as cues, and has no screen reader support. The patcher changes how the app connects, not how it is played,
so it cannot change that. The setup screens it adds (server address, QR code scan, game speed and account) use the
phone's standard controls.

If something in arcane-patcher itself (its setup, its documentation, or a screen it adds) is hard to use with
assistive technology, please open an issue. Use the feature request form, and say which tool or setup you use.
