"""作業系統操作的統一入口：依 config.WINDOWS 選 macos 或 windows 的實作，對上是同一組函式（ADR 0043）。
實作在函式內才 import：不預載平台模組，Windows 專用套件也用到才載入。"""
