name: CI

on:
  push:
    branches: [main]
    tags: ['v*']
  pull_request:
    branches: [main]

permissions:
  contents: read

concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

jobs:
  test:
    name: Unit and contract tests
    if: "!startsWith(github.ref, 'refs/tags/')"
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - name: Install package and dev tools
        run: |
          python -m pip install --upgrade pip
          pip install -e .[dev]
      - name: Lint
        run: ruff check .
      - name: Test
        run: python -m pytest -m 'not kvm and not integration' --cov=src --cov=guest --cov-report=term-missing

  build-smoke:
    name: Build and smoke-test the API image
    if: "!startsWith(github.ref, 'refs/tags/')"
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: docker/setup-buildx-action@v3
      - name: Build the api image (no push, no KVM required)
        uses: docker/build-push-action@v6
        with:
          context: .
          target: api
          load: true
          push: false
          tags: firebrowse-api:ci
          cache-from: type=gha
          cache-to: type=gha,mode=max
      - name: Boot the artifact and run the smoke test
        env:
          FB_SUPERADMIN_TOKEN: ${{ secrets.CI_SMOKE_TOKEN }}
        run: |
          : "${FB_SUPERADMIN_TOKEN:=ci-smoke-0123456789abcdef0123456789abcdef}"
          docker run -d --name fbapi -e FB_SUPERADMIN_TOKEN="$FB_SUPERADMIN_TOKEN" -p 8080:8000 firebrowse-api:ci
          set +e
          python scripts/ci-smoke.py http://127.0.0.1:8080
          smoke_status=$?
          set -e
          if [ "$smoke_status" -ne 0 ]; then
            echo "::group::fbapi container logs"
            docker logs fbapi
            echo "::endgroup::"
            exit "$smoke_status"
          fi
      - name: Stop the container
        if: always()
        run: docker rm -f fbapi || true

  publish:
    name: Publish images to GHCR
    if: startsWith(github.ref, 'refs/tags/v')
    runs-on: ubuntu-latest
    permissions:
      contents: read
      packages: write
    steps:
      - uses: actions/checkout@v4
      - uses: docker/setup-buildx-action@v3
      - uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
      - name: Docker metadata (api)
        id: meta_api
        uses: docker/metadata-action@v5
        with:
          images: ghcr.io/${{ github.repository }}-api
          tags: |
            type=semver,pattern={{version}}
            type=semver,pattern={{major}}.{{minor}}
            type=sha
            type=raw,value=latest,enable=true
      - name: Build and push api
        uses: docker/build-push-action@v6
        with:
          context: .
          target: api
          platforms: linux/amd64
          push: true
          tags: ${{ steps.meta_api.outputs.tags }}
          labels: ${{ steps.meta_api.outputs.labels }}
      - name: Docker metadata (runner)
        id: meta_runner
        uses: docker/metadata-action@v5
        with:
          images: ghcr.io/${{ github.repository }}-runner
          tags: |
            type=semver,pattern={{version}}
            type=semver,pattern={{major}}.{{minor}}
            type=sha
            type=raw,value=latest,enable=true
      - name: Build and push runner
        uses: docker/build-push-action@v6
        with:
          context: .
          target: runner
          platforms: linux/amd64
          push: true
          tags: ${{ steps.meta_runner.outputs.tags }}
          labels: ${{ steps.meta_runner.outputs.labels }}
