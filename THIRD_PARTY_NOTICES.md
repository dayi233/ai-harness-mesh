# Third-party notices

AI Harness Mesh and its bundled DSH plugin use the MIT license in [LICENSE](LICENSE). Host clients, model providers and their services are obtained separately. Their own terms apply. Product names identify integrations and do not imply endorsement.

Magpie is acknowledged for ideas about client discovery and onboarding. Open-source Harness architectures informed the functional requirements for planning, multi-agent work and handoff. Contributors should identify any incorporated upstream code and preserve the corresponding notices.

## Windows runtime

The source and Windows archives carry the following notices for the packaged runtime.

| Component | Role | Included notice |
|---|---|---|
| CPython 3.14.11 | Windows x64 runtime (bundles Expat 2.11.0, OpenSSL 3.5.10, SQLite 3.50.4) | [Python](licenses/Python.txt) |
| pypdf 7.4.2 | Optional PDF text preview in a separate process | [pypdf](licenses/pypdf.txt) |
| cryptography 51.0.1 | Ed25519 release signature verification (Apache-2.0 / BSD-3-Clause, includes OpenSSL) | [cryptography](licenses/cryptography.txt) |
| cffi 2.1.1 | C FFI runtime dependency of cryptography | [cffi](licenses/cffi.txt) |
| pycparser 3.12 | C parser dependency of cffi | [pycparser](licenses/pycparser.txt) |
| PyInstaller | Executable bootloader and distribution exception | [PyInstaller](licenses/PyInstaller.txt) |
| Tcl and Tk | Native folder chooser | [Tcl/Tk](licenses/Tcl-Tk.txt) |
| websocket-client 1.8.0 | Optional Codex shared-session transport, Apache-2.0 | [websocket-client](licenses/websocket-client.txt) |

Node.js, Playwright, browsers, Codex, Antigravity and DeepSeek Harness are separate developer or user installations. Keep runtime notices with redistributed builds and review any added dependencies before release.
