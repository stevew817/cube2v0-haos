# Builder for the Cube-2v0-EU radio firmware (tools/radio/firmware).
#
# Gecko SDK 4.4.6 is the last SDK line that supports Series 1 parts such as the
# EFR32MG12. slc-cli 6.0.22 still generates Gecko SDK 4.4 projects, provided it
# is given Silicon Labs' Python adapter pack with --tool-path. silabs.com
# refuses scripted downloads, so every tool comes from updates.silabs.com,
# GitHub or Arm, pinned by SHA-256. GBLs are written by make_gbl.py, so
# Simplicity Commander is not needed.
FROM debian:trixie-slim

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl unzip xz-utils make python3 \
    && rm -rf /var/lib/apt/lists/*

ARG SILABS=https://updates.silabs.com/studio/v6/updates/update_site/archives
RUN set -eux; cd /tmp; \
    fetch() { curl -fsSL -o "$1" "$2"; echo "$3  $1" | sha256sum -c -; }; \
    fetch slc.zip  $SILABS/slc-cli/6.0.22/slc-cli.linux.gtk.x86_64.zip \
        f05e078b369d7e7dbfa31bdd2ad8edf61f04a9291393deab4702137639ba7d19; \
    fetch jre.zip  $SILABS/java21/21.0.6/linux.x86_64_21.0.6.zip \
        5382fa98bcc66fc3aef48792a3e84328eca16afa9bf97517527e92812516ee50; \
    fetch py.zip   $SILABS/python/3.10.3/python.3.10.3.gtk.linux.x86_64.zip \
        26f56b1cfa05b2b3b7dafb2c2a5e3c19498389c34dfe68be800f71f476c86363; \
    mkdir -p /opt/silabs; \
    unzip -q slc.zip -d /opt/silabs; \
    unzip -q jre.zip -d /opt/silabs/java; \
    unzip -q py.zip -d /opt/silabs; \
    mv /opt/silabs/java/linux.x86_64_21.0.6 /opt/silabs/java21; \
    rm -rf /opt/silabs/java slc.zip jre.zip py.zip; \
    # The JRE zip has a 0700 top-level directory; the build runs as the host user.
    chmod -R a+rX /opt/silabs; \
    test -x /opt/silabs/slc_cli/slc; test -f /opt/silabs/python/apack.json

RUN set -eux; cd /tmp; \
    curl -fsSL -o gcc.tar.xz https://armkeil.blob.core.windows.net/developer/Files/downloads/gnu/12.2.rel1/binrel/arm-gnu-toolchain-12.2.rel1-x86_64-arm-none-eabi.tar.xz; \
    echo "84be93d0f9e96a15addd490b6e237f588c641c8afdf90e7610a628007fc96867  gcc.tar.xz" | sha256sum -c -; \
    tar -C /opt -xf gcc.tar.xz; \
    mv /opt/arm-gnu-toolchain-12.2.rel1-x86_64-arm-none-eabi /opt/gcc-arm-none-eabi; \
    rm gcc.tar.xz

RUN set -eux; cd /tmp; \
    curl -fsSL -o gsdk.zip https://github.com/SiliconLabs/gecko_sdk/releases/download/v4.4.6/gecko-sdk.zip; \
    echo "57edbc21ec9f9aa37e2b3dc6f68bff0d3823f5abd421cb31bbdd0c5048ff0839  gsdk.zip" | sha256sum -c -; \
    unzip -q gsdk.zip -d /opt/gecko_sdk_4.4.6; \
    rm gsdk.zip; \
    grep -q 'version: "4.4.6"' /opt/gecko_sdk_4.4.6/gecko_sdk.slcs

ENV PATH=/opt/silabs/java21/jre/bin:/opt/gcc-arm-none-eabi/bin:/opt/silabs/slc_cli:$PATH \
    GSDK=/opt/gecko_sdk_4.4.6 \
    SLC_PYTHON_PACK=/opt/silabs/python \
    GCC_DIR=/opt/gcc-arm-none-eabi \
    HOME=/tmp
