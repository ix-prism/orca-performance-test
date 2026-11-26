@echo off
rem Windows shortcut entry: sets PYTHONPATH (prefer "pip install -e ." first)
setlocal
set PYTHONPATH=%~dp0src;%PYTHONPATH%
python -m orca_perf.cli %*
endlocal
