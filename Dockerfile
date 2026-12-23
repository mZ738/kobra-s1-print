# syntax=docker/dockerfile:1
# kobra-s1-print: web UI for the Anycubic Kobra S1 (upload, 3D view, auto-slice, print, spool tracking).
# Not affiliated with Anycubic. See README.md.

# Stage 1: fetch and verify the slicer package, three.js and mpegts.js.
FROM ubuntu:resolute@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS holen
# The Anycubic apt repository is unsigned (Release.gpg -> 403), so the .deb is pinned by SHA-256.
ARG ASN_DEB=AnycubicSlicerNext_linux-v2.0.0.7-20261126040754.deb
ARG ASN_SHA256=fd6c63718b6dc8aee080562f5697e47570fb6b36db1bd703620a7ddae69713a2
ARG THREE_VERSION=0.187.0
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL -o /tmp/asn.deb "https://cdn-universe-slicer.anycubic.com/prod/pool/main/a/anycubicslicernext/${ASN_DEB}" && \
    echo "${ASN_SHA256}  /tmp/asn.deb" | sha256sum -c -
COPY vendor.sha256 /tmp/vendor.sha256
WORKDIR /vendor
RUN while read -r sum pfad; do \
      mkdir -p "$(dirname "$pfad")" && \
      curl -fsSL -o "$pfad" "https://cdn.jsdelivr.net/npm/three@${THREE_VERSION}/${pfad}" || exit 1; \
    done < /tmp/vendor.sha256 && sha256sum -c /tmp/vendor.sha256
# mpegts.js (Apache-2.0) plays the printer camera FLV stream in the browser
ARG MPEGTS_VERSION=1.8.2
ARG MPEGTS_SHA256=bda31748736a69cb610c2edf4623e633f1f4f47b5bda83668c8d287e51b0c3a8
RUN mkdir -p /vendor/mpegts && curl -fsSL -o /vendor/mpegts/mpegts.js "https://cdn.jsdelivr.net/npm/mpegts.js@${MPEGTS_VERSION}/dist/mpegts.js" &&     echo "${MPEGTS_SHA256}  /vendor/mpegts/mpegts.js" | sha256sum -c -

# Stage 2: runtime. Python packages come from the distribution.
FROM ubuntu:resolute@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
ARG ASN_VERSION=2.0.0.7
LABEL org.opencontainers.image.title="kobra-s1-print" \
      org.opencontainers.image.description="Upload, auto-slice and print for the Anycubic Kobra S1 (LAN mode)" \
      org.opencontainers.image.source="https://github.com/mZ738/kobra-s1-print" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="1.11.1-asn${ASN_VERSION}"
COPY --from=holen /tmp/asn.deb /tmp/asn.deb
# xvfb: the slicer needs a display even in command-line mode.
# hadolint ignore=DL3008
RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 python3-starlette python3-uvicorn python3-multipart python3-paho-mqtt python3-cryptography xvfb xauth gstreamer1.0-libav libwayland-bin /tmp/asn.deb && \
    rm -rf /tmp/asn.deb /var/lib/apt/lists/* && \
    useradd --system --create-home --uid 10001 druck && \
    install -d -o druck -g druck /data
COPY --from=holen /vendor/build /app/static/vendor/three
COPY --from=holen /vendor/examples/jsm /app/static/vendor/addons
COPY --from=holen /vendor/mpegts /app/static/vendor/mpegts
COPY app/ /app/
USER druck
ENV SLICER=/usr/bin/AnycubicSlicerNext \
    PROFILE_DIR=/usr/share/AnycubicSlicerNext/resources/profiles/Anycubic \
    DATA_DIR=/data \
    ASN_VERSION=${ASN_VERSION} \
    FORWARDED_ALLOW_IPS=127.0.0.1
EXPOSE 8080
VOLUME /data
CMD ["python3", "-m", "uvicorn", "druck:app", "--app-dir", "/app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
