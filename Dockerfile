# Builder image for cube2v0-haos. Reuses the Home Assistant OS toolchain
# (Debian Trixie + DinD) so hosts only need Docker.
FROM debian:trixie

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Docker (DinD for Supervisor container fetch during HAOS build)
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && . /etc/os-release \
    && printf '%s\n' \
        'Types: deb' \
        'URIs: https://download.docker.com/linux/debian' \
        "Suites: $VERSION_CODENAME" \
        'Components: stable' \
        "Architectures: $(dpkg --print-architecture)" \
        'Signed-By: /etc/apt/keyrings/docker.asc' \
        > /etc/apt/sources.list.d/docker.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        docker-ce \
    && rm -rf /var/lib/apt/lists/*

# Build tools (aligned with operating-system/Dockerfile) + dtc for board overlays
RUN apt-get update && apt-get install -y --no-install-recommends \
        automake \
        bash \
        bc \
        binutils \
        build-essential \
        bzip2 \
        cpio \
        device-tree-compiler \
        e2fsprogs \
        file \
        git \
        graphviz \
        help2man \
        jq \
        make \
        ncurses-dev \
        openssh-client \
        openssl \
        patch \
        perl \
        pigz \
        python3 \
        python3-matplotlib \
        python-is-python3 \
        qemu-utils \
        rsync \
        skopeo \
        sudo \
        texinfo \
        unzip \
        vim \
        wget \
        zip \
    && rm -rf /var/lib/apt/lists/*

# Entrypoint starts dockerd and drops privileges, preserving cube2v0 env vars
# (stock HAOS entry.sh uses sudo without --preserve-env, which broke build.sh).
COPY scripts/docker-entry.sh /usr/sbin/entry.sh
RUN chmod +x /usr/sbin/entry.sh
ENTRYPOINT ["/usr/sbin/entry.sh"]

WORKDIR /build
