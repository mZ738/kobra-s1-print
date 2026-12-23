# Third-party notices

The code in this repository is MIT-licensed (see `LICENSE`). Nothing below is stored in the repository except the icon; everything else is downloaded or installed **when the Docker image is built**.

| Component | Version | License | How it gets into the image |
|---|---|---|---|
| [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) | 2.0.0.7 (`.deb`) | AGPL-3.0 | downloaded from Anycubic's package server, pinned by SHA-256 |
| [three.js](https://github.com/mrdoob/three.js) incl. loaders, OrbitControls, fflate | 0.187.0 | MIT | downloaded from jsDelivr, checked against `vendor.sha256` |
| [mpegts.js](https://github.com/xqq/mpegts.js) | 1.8.2 | Apache-2.0 | downloaded from jsDelivr, pinned by SHA-256 |
| [Starlette](https://github.com/encode/starlette), [uvicorn](https://github.com/encode/uvicorn) | Ubuntu 24.04 packages | BSD-3-Clause | apt |
| [python-multipart](https://github.com/Kludex/python-multipart) | Ubuntu 24.04 package | Apache-2.0 | apt |
| [Eclipse Paho MQTT Python](https://github.com/eclipse-paho/paho.mqtt.python) | Ubuntu 24.04 package | EPL-2.0 / EDL-1.0 | apt |
| [cryptography](https://github.com/pyca/cryptography) | Ubuntu 24.04 package | Apache-2.0 OR BSD-3-Clause | apt |
| Icon `app/static/icon.svg` (`printer-3d`) | – | Apache-2.0, [Pictogrammers Material Design Icons](https://github.com/Templarian/MaterialDesign) | in this repository |

**If you distribute a built image**, it contains Anycubic Slicer Next, and the AGPL-3.0 obligations for the slicer apply to that distribution. This project does not publish images.

**Protocol knowledge.** The LAN protocol in `app/printer.py` and the spool accounting in `app/spools.py` are independent implementations based on facts read from [chrisfore/anycubic_ha_local](https://github.com/chrisfore/anycubic_ha_local) (AGPL-3.0) and [Nino6689/hass-anycubic](https://github.com/Nino6689/hass-anycubic) (GPL-3.0). No code was copied from either project.
