#!/usr/bin/env python3
"""命令行客户端入口：python chat.py --help"""
import sys
from chatroom.client import main

if __name__ == "__main__":
    sys.exit(main())
