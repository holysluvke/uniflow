#!/bin/bash
set -eu
cd "$HOME/uniflow"
exec venv/bin/python -m scripts.task_jobs process_deadlines
