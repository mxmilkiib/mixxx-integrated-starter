#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: build-linux.sh --kind deb|rpm|pacman --source DIR --dist DIR --metadata FILE --base-tools DIR [--manjaro-branch stable|unstable]
EOF
}

kind=""
manjaro_branch=""
source_dir=""
dist_dir=""
metadata_file=""
base_tools_dir=""

while (($#)); do
    case "$1" in
        --kind)
            kind="$2"
            shift 2
            ;;
        --manjaro-branch)
            manjaro_branch="$2"
            shift 2
            ;;
        --source)
            source_dir="$2"
            shift 2
            ;;
        --dist)
            dist_dir="$2"
            shift 2
            ;;
        --metadata)
            metadata_file="$2"
            shift 2
            ;;
        --base-tools)
            base_tools_dir="$2"
            shift 2
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

case "$kind" in
    deb|rpm|pacman) ;;
    *)
        echo "Unsupported or missing package kind: $kind" >&2
        usage >&2
        exit 2
        ;;
esac

if [[ "$kind" == "pacman" ]]; then
    case "$manjaro_branch" in
        stable|unstable) ;;
        *)
            echo "A pacman build requires --manjaro-branch stable or unstable" >&2
            exit 2
            ;;
    esac
fi

for required_path in "$source_dir" "$dist_dir" "$metadata_file" "$base_tools_dir"; do
    if [[ ! -e "$required_path" ]]; then
        echo "Required path does not exist: $required_path" >&2
        exit 2
    fi
done

json_value() {
    python3 - "$metadata_file" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as metadata:
    print(json.load(metadata)[sys.argv[2]])
PY
}

git_describe=$(json_value git_describe)
git_commit_date=$(json_value git_commit_date)
package_version=$(json_value package_version)
build_dir="$source_dir/build"

copy_required() {
    local directory="$1"
    local pattern="$2"
    local description="$3"
    local files=()

    mapfile -t files < <(find "$directory" -maxdepth 1 -type f -name "$pattern" | sort)
    if ((${#files[@]} == 0)); then
        echo "No $description found in $directory" >&2
        exit 1
    fi
    cp "${files[@]}" "$dist_dir/"
}

case "$kind" in
    deb)
        bash "$base_tools_dir/debian_buildenv.sh" setup
        ;;
    rpm)
        dnf install -y rpm-build pipewire-devel
        bash "$base_tools_dir/rpm_buildenv.sh" setup
        ;;
    pacman)
        pacman -S --needed --noconfirm \
            base-devel cmake pkgconf protobuf vamp-plugin-sdk \
            chromaprint libid3tag rubberband soundtouch \
            lame libogg libmad libvorbis libmp4v2 faad2 opusfile wavpack \
            libshout libsndfile portmidi portaudio libmodplug \
            sqlite upower lilv libebur128 \
            qt6-declarative qtkeychain-qt6 qt6-svg qt6-shadertools \
            qt6-5compat qt6-multimedia qt6-multimedia-ffmpeg qt6-scxml microsoft-gsl \
            hidapi ffmpeg fftw flac glu pipewire pipewire-jack libusb jsoncpp \
            mesa ttf-dejavu gtest zlib taglib libkeyfinder
        ;;
esac

# Container test environments have no sound card. Point ALSA at a null device.
printf 'pcm.!default {\n  type null\n}\npcm.sysdefault null\n' > /etc/asound.conf

export CFLAGS="${CFLAGS:+$CFLAGS }-Wno-error=stringop-overflow"
export CXXFLAGS="${CXXFLAGS:+$CXXFLAGS }-Wno-error=stringop-overflow"

cmake -S "$source_dir" -B "$build_dir" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX=/usr \
    -DBUILD_TESTING=ON \
    -DINSTALL_USER_UDEV_RULES=OFF \
    -DDEBUG_ASSERTIONS_FATAL=OFF \
    -DQML=ON \
    -DGIT_DESCRIBE="$git_describe" \
    -DGIT_COMMIT_DATE="$git_commit_date"

jobs=$(( $(nproc) - 2 ))
if ((jobs < 1)); then
    jobs=1
fi
cmake --build "$build_dir" --parallel "$jobs"
ctest --test-dir "$build_dir" --no-tests=error --timeout 45 --output-on-failure

case "$kind" in
    deb)
        (cd "$build_dir" && cpack -G 'DEB;TGZ')
        copy_required "$build_dir" '*.deb' 'Debian packages'
        copy_required "$build_dir" '*.tar.gz' 'generic tar archives'
        ;;
    rpm)
        (cd "$build_dir" && cpack -G RPM)
        copy_required "$build_dir" '*.rpm' 'RPM packages'
        ;;
    pacman)
        workspace_dir=$(dirname "$dist_dir")
        staging_dir="$workspace_dir/staging"
        pkg_dir="$workspace_dir/pkgbuild"
        for generated_dir in "$staging_dir" "$pkg_dir"; do
            if [[ -e "$generated_dir" ]]; then
                echo "Refusing to reuse generated directory: $generated_dir" >&2
                exit 1
            fi
            mkdir -p "$generated_dir"
        done

        DESTDIR="$staging_dir" cmake --install "$build_dir" --config Release
        chmod -R a+rX "$staging_dir"

        mixxx_bin=$(find "$staging_dir" -type f -path '*/bin/mixxx' -print -quit)
        if [[ -z "$mixxx_bin" ]]; then
            echo "No installed mixxx binary found in $staging_dir" >&2
            exit 1
        fi
        staging_usr=$(dirname "$(dirname "$mixxx_bin")")

        mapfile -t linked_packages < <(
            ldd "$mixxx_bin" 2>/dev/null \
                | awk '/=> \// {print $3}' \
                | while read -r lib; do pacman -Qo "$lib" 2>/dev/null || true; done \
                | sed -n 's/.*is owned by \([^ ]*\) .*/\1/p' \
                | sort -u
        )

        extra_packages=(
            hicolor-icon-theme
            qt6-base
            qt6-declarative
            qt6-svg
            qt6-shadertools
            qt6-5compat
            qt6-multimedia
            qt6-multimedia-ffmpeg
            qt6-scxml
            qtkeychain-qt6
        )
        dependency_names=()
        declare -A seen_dependencies=()
        for package_name in "${linked_packages[@]}" "${extra_packages[@]}"; do
            [[ -n "$package_name" ]] || continue
            [[ "$package_name" == "glibc" || "$package_name" == "gcc" ]] && continue
            if [[ -z "${seen_dependencies[$package_name]+x}" ]]; then
                seen_dependencies[$package_name]=1
                dependency_names+=("$package_name")
            fi
        done
        depends_text=$(printf "'%s' " "${dependency_names[@]}")
        pkgver="${package_version}_${manjaro_branch}"

        cat > "$pkg_dir/PKGBUILD" <<EOF
pkgname=mixxx-integrated-test
pkgver=$pkgver
pkgrel=1
pkgdesc="Digital DJ software (integrated test build, Manjaro $manjaro_branch)"
arch=('x86_64')
url="https://mixxx.org"
license=('GPL-3.0-only')
depends=($depends_text)
conflicts=('mixxx' 'mixxx-git')
provides=('mixxx')
options=('!strip' '!emptydirs')

package() {
  mkdir -p "\${pkgdir}/usr"
  cp -a "$staging_usr/." "\${pkgdir}/usr/"
}
EOF

        if ! id builder >/dev/null 2>&1; then
            useradd -m -s /bin/bash builder
        fi
        chown -R builder:builder "$pkg_dir"
        quoted_pkg_dir=$(printf '%q' "$pkg_dir")
        su builder -c "cd $quoted_pkg_dir && makepkg -f --noconfirm"
        copy_required "$pkg_dir" '*.pkg.tar.zst' 'Manjaro packages'
        ;;
esac
