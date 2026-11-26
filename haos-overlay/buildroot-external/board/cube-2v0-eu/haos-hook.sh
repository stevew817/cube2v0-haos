#!/bin/bash
# shellcheck disable=SC2155

# Compile a .dtso that may contain #include <dt-bindings/...> (needs cpp),
# matching the kernel's DTC preprocessing flow.
function cube2v0_compile_dtso() {
    local dtso="${1:?}"
    local out_dtbo="${2:?}"
    local include_dir="${3:?}"
    local tmp_dts
    local rc=0

    tmp_dts="$(mktemp "${TMPDIR:-/tmp}/cube2v0-XXXXXX.dts")"
    # Kernel-style preprocess: expand GPIO/pinctrl macros before dtc.
    # Includes come from the board overlay tree (not BUILD_DIR/linux-*), because
    # post-image may run after the kernel build dir is gone or rearranged.
    if ! cpp -nostdinc -undef -D__DTS__ -x assembler-with-cpp \
        -I "${include_dir}" \
        "${dtso}" >"${tmp_dts}"; then
        echo "ERROR: cpp failed for ${dtso}" >&2
        rm -f "${tmp_dts}"
        return 1
    fi

    if dtc -@ -I dts -O dtb -o "${out_dtbo}" "${tmp_dts}"; then
        rm -f "${tmp_dts}"
        return 0
    fi
    rc=$?
    rm -f "${tmp_dts}"
    return "${rc}"
}

function haos_pre_image() {
    local BOOT_DATA="$(path_boot_dir)"
    local OVERLAY_SRC="${BOARD_DIR}/overlays"
    local INCLUDE_DIR="${OVERLAY_SRC}/include"
    local dtso
    local name
    local failed=0

    cp "${BINARIES_DIR}/boot.scr" "${BOOT_DATA}/boot.scr"
    cp "${BINARIES_DIR}"/*.dtb "${BOOT_DATA}/"

    cp "${BOARD_DIR}/boot-env.txt" "${BOOT_DATA}/haos-config.txt"
    cp "${BOARD_DIR}/cmdline.txt" "${BOOT_DATA}/cmdline.txt"

    # Compile and install radio power DT overlays when dtc is available.
    # The *-power-on.dtso files #include dt-bindings headers, so raw dtc fails
    # with "syntax error" on '#include' — preprocess with cpp first.
    if command -v dtc >/dev/null 2>&1 && command -v cpp >/dev/null 2>&1 \
        && [ -d "${OVERLAY_SRC}" ]; then
        if [ ! -f "${INCLUDE_DIR}/dt-bindings/gpio/gpio.h" ] \
            || [ ! -f "${INCLUDE_DIR}/dt-bindings/pinctrl/rockchip.h" ]; then
            echo "ERROR: missing dt-bindings under ${INCLUDE_DIR}" >&2
            return 1
        fi

        mkdir -p "${BOOT_DATA}/overlays"
        for dtso in "${OVERLAY_SRC}"/*.dtso; do
            [ -f "${dtso}" ] || continue
            name="$(basename "${dtso}" .dtso)"
            if cube2v0_compile_dtso "${dtso}" "${BOOT_DATA}/overlays/${name}.dtbo" "${INCLUDE_DIR}"; then
                echo "Installed DT overlay ${name}.dtbo"
            else
                echo "ERROR: failed to compile ${dtso}" >&2
                failed=1
            fi
        done
        [ "${failed}" -eq 0 ] || return 1
    elif [ -d "${OVERLAY_SRC}" ] && compgen -G "${OVERLAY_SRC}/*.dtso" >/dev/null; then
        echo "ERROR: dtc/cpp missing but DT overlays are present in ${OVERLAY_SRC}" >&2
        return 1
    fi
}


function haos_post_image() {
    convert_disk_image_xz
}
