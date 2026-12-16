"""Launcher: `python run.py [--model small] [--language pt] [--mode typing] ...`"""
import sys

from ecoa.main import main

if __name__ == "__main__":
    sys.exit(main())
