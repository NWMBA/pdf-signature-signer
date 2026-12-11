#!/bin/bash
# Use the project virtualenv: it has the pinned PyMuPDF/PyQt6 versions.
# The system python3 may carry different PyMuPDF releases with different PDF behaviour.
cd "$(dirname "$(readlink -f "$0")")"
exec .venv/bin/python -m signature_signer "$@"
