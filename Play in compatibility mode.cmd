@echo off
pushd "%~dp0"
start "" "runtime\pythonw.exe" -E -s -B desktop.py --compatibility
popd
