#!/bin/bash
cd "$(dirname "$0")"
python3 server.py
echo
read -r -p "Press Return to close..."
