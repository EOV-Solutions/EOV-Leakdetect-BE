#!/usr/bin/env bash
# Build image BE và đẩy lên Harbor.
#   ./build_and_push.sh                     build + push, tag latest
#   ./build_and_push.sh --tag 2026.12.12    đặt tag
#   ./build_and_push.sh --no-push           chỉ build
#   ./build_and_push.sh --no-cache          build lại từ đầu
# Biến môi trường: HARBOR_HOST, HARBOR_PROJECT, IMAGE_NAME, TAG, HARBOR_USER, HARBOR_PASS.
set -euo pipefail

HARBOR_HOST="${HARBOR_HOST:-10.0.10.10:8063}"
HARBOR_PROJECT="${HARBOR_PROJECT:-leak-detect}"
IMAGE_NAME="${IMAGE_NAME:-leakdetect-be}"
TAG="${TAG:-latest}"
PUSH=true
BUILD_ARGS=()

die() { echo "[LỖI] $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "--tag cần một giá trị."
      TAG="$2"; shift 2 ;;
    --no-push)  PUSH=false; shift ;;
    --no-cache) BUILD_ARGS+=(--no-cache); shift ;;
    -h|--help)  sed -n '2,7p' "$0"; exit 0 ;;
    *) die "Không hiểu tuỳ chọn: $1 (xem --help)" ;;
  esac
done

command -v docker >/dev/null || die "Không thấy docker."
cd "$(dirname "${BASH_SOURCE[0]}")"

IMAGE="${HARBOR_HOST}/${HARBOR_PROJECT}/${IMAGE_NAME}:${TAG}"
echo "Image: ${IMAGE}  (push: ${PUSH})"

if [[ "$PUSH" == "true" && -n "${HARBOR_USER:-}" && -n "${HARBOR_PASS:-}" ]]; then
  echo "$HARBOR_PASS" | docker login "$HARBOR_HOST" --username "$HARBOR_USER" --password-stdin
fi

docker build "${BUILD_ARGS[@]}" -t "$IMAGE" .

if [[ "$PUSH" == "true" ]]; then
  docker push "$IMAGE" || die "Push lỗi. Đã đăng nhập chưa? docker login ${HARBOR_HOST}"
  echo "Xong. Sửa image trong k8s/backend-deployment.yaml và k8s/db-init-job.yaml thành:"
  echo "  image: ${IMAGE}"
fi
