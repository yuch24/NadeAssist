# NadeAssist

A local-first CS2 lineup notebook for Windows. [中文](README.md)

Trim your own footage, group clips by throw position, review practice progress and exchange authorized content as .nadepack files. F8 opens the library and may switch focus in exclusive fullscreen. Phone pairing uses HTTP on a trusted LAN.

![Editor with synthetic video](docs/workbench.png)

## Source beta

Install Python 3.12 and FFmpeg with ffprobe, libx264 and AAC on PATH. From the extracted project directory run the following in PowerShell.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app
```

The interface is in Simplified Chinese. Start with your own footage. No game assets, videos or installers are included. Automatic network retrieval of map assets defaults to off for new profiles. This independent project is unaffiliated with Valve.

[GPL-3.0-only](LICENSE) · [Dependencies](THIRD_PARTY_NOTICES.md)
