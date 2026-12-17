#!/bin/bash
cd "$(dirname "$0")"
if ! python3 -m pip install -r requirements.txt; then
  echo
  echo "Setup did not finish. Check the error above, then run this file again."
  read -r -p "Press Return to close..."
  exit 1
fi
echo
echo "Setup complete. Double-click START.command whenever you want to use the viewer."
read -r -p "Press Return to close..."
