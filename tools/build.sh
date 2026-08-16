#!/bin/bash
# 编译 jydec 解密工具（macOS / Apple Silicon）
set -euo pipefail
cd "$(dirname "$0")"
clang++ -std=c++17 -O2 -arch arm64 jydec.cpp -o jydec
echo "built: $(pwd)/jydec"
