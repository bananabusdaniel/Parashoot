# Components and release review

ParaShoot has its own app, queue and voice adapters. The earlier [Jarvis project](https://github.com/plazatm/skydive-jarvis-voice) inspired the shortcut interaction. No Jarvis runtime or source is required or distributed. ParaShoot is independent of OpenAI and Apple.

The standard build uses macOS system utilities and voices supplied by the operating system. Its internal Python runtime and dependencies are bundled using PyInstaller. Each build places a dependency inventory and the detected licenses in the app's Resources folder. This includes build dependencies and may omit notices for native libraries embedded inside wheels. Check the final files and applicable redistribution terms before publishing.

The larger developer build adds [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx), ONNX Runtime, eSpeak-related components, [MLX Audio](https://github.com/Blaizzy/mlx-audio) and their dependencies. Check copyleft requirements for native phonemizers, including provision of corresponding source where applicable. Review the full build separately before redistribution. No neural weights or Apple voices are included in the source or disk image. Check each selected model and voice's terms before downloading or redistributing. Asset origins and pinned checksums are in service/model_assets.py.
