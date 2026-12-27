# Other people's work in Coeus

Coeus itself is under the [MIT licence](LICENSE). These parts keep their own licence.

In this repository:

| Part | Licence | Notice |
| --- | --- | --- |
| hls.js 1.7.5, with url-toolkit and eventemitter3 inside | Apache 2.0, MIT for eventemitter3 | [hls.js](coeus/web/static/vendor/hls.LICENSE), [the two inside](coeus/web/static/vendor/hls.THIRD-PARTY.txt), [Apache text](coeus/web/static/vendor/APACHE-2.0.txt) |
| Archivo typeface | SIL Open Font License 1.1 | [Archivo](coeus/web/static/fonts/archivo.LICENSE) |
| Graphify skill for coding agents, not part of the app | Apache 2.0 | [licence](.claude/skills/graphify/LICENSE), [notice](.claude/skills/graphify/NOTICE), [older MIT text](.claude/skills/graphify/LICENSE-MIT) |

Downloaded from the [OpenCV Zoo](https://github.com/opencv/opencv_zoo) when Coeus is built or first used, and included in a
ready-made Docker image:

| Model | Licence |
| --- | --- |
| YuNet, finds faces | MIT, Copyright (c) 2020 Shiqi Yu, same text as [Coeus's licence](LICENSE) |
| SFace, compares faces | [Apache 2.0](coeus/web/static/vendor/APACHE-2.0.txt) |
| NanoDet, finds people | [Apache 2.0](coeus/web/static/vendor/APACHE-2.0.txt) |

The Python packages in `requirements.txt` and ffmpeg are installed separately, each under its own licence.
A ready-made image also holds Debian packages; their licences are in `/usr/share/doc` inside it.
