# 0049 CI 在 Windows 與 macOS 跑離線 pytest

- 狀態：採用（修改 [0025](0025-static-checks.md)「CI 不跑 pytest」）
- 日期：2026-12-27
- 來源：[Windows 計畫](../plans/completed/2026-12-27-windows-port.md) §4.6

## 背景

0025 時 pytest 依賴 Apple 限定的套件，CI 跑不了。現在離線測試不需要那些套件，而且兩個平台的實作都用假的系統 API 測，在哪個平台都能跑。只在一台機器上測，看不出改動有沒有弄壞另一個平台。

## 決定

1. `.github/workflows/lint.yml` 加 `pytest` 工作：Windows 與 macOS 各跑一次離線測試；`desktop` 工作也加上 Windows。原本的 Ubuntu 檢查不變。
2. CI 不放金鑰、模型檔，不操作桌面、不用麥克風。缺模型檔的測試照原本的條件略過。
3. 套件清單與 README 的安裝指令相同，等於順便檢查照文件能不能裝起來。

## 影響

- 綠燈不代表實機可用：代管的機器是 Windows Server 與虛擬機，也不跑 live／cloud／app。
- 寫這份 ADR 時還沒有推送，只在本機用沒有模型檔的乾淨環境確認過 Windows 這一份；macOS 那一份從第一次推送開始，以 GitHub 的檢查結果為準。
