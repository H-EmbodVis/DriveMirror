#!/bin/bash
# Install the official Blender 5.2.2 LTS Linux build (the version of the reported runs) into /opt/blender.
# The checksum is the one published in https://download.blender.org/release/Blender5.2/blender-5.2.2.sha256
set -euo pipefail
version=5.2.2
filename="blender-${version}-linux-x64.tar.xz"
base_url="https://download.blender.org/release/Blender5.2"
checksum=84098912789dc450e95697c4184fb8a90acbe5111c2ba4aede3fecb57806a168
curl --fail --location --retry 3 "${base_url}/${filename}" -o "/tmp/${filename}" || \
    curl --fail --location --retry 3 "https://mirrors.ocf.berkeley.edu/blender/release/Blender5.2/${filename}" -o "/tmp/${filename}"
cd /tmp
printf '%s  %s\n' "$checksum" "$filename" | sha256sum --check -
mkdir -p /opt/blender
tar -xJf "$filename" --strip-components=1 -C /opt/blender
rm "/tmp/${filename}"
/opt/blender/blender --background --factory-startup --python-exit-code 2 \
    --python-expr 'import bpy; assert bpy.app.version == (5, 2, 2), bpy.app.version_string; print(bpy.app.version_string)'
