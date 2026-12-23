#!/usr/bin/env bash

set -e
cd "$(dirname "${BASH_SOURCE[0]}")"

printf 'Storefront and API: http://127.0.0.1:8000/\nAdmin:              http://127.0.0.1:8000/admin/\nPress Ctrl+C to stop.\n'
exec python3 -m api.server
