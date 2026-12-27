# 0048 Windows 的桌面角色：工具視窗、不搶 Alt+Space，移動時固定大小

- 狀態：採用
- 日期：2026-12-27
- 來源：[Windows 計畫](../plans/completed/2026-12-27-windows-port.md) §3.5 第 8 點、§4.5

## 背景

視窗設定原本照 macOS 寫：`type: 'panel'` 與 `setVisibleOnAllWorkspaces` 在 Windows 沒有作用，角色與聊天室會出現在 Alt+Tab；聊天室的 `floating` 層級低於工作列；預設快捷鍵 Alt+Space 是 Windows 每個視窗的系統選單。

另外實測：縮放比例不是整數時，Electron 每次 `setPosition` 都讓視窗變大。移動 40 次後，125% 的角色從 361×561 變成 401×601，175% 的聊天室從 422×601 變成 449×627；100%、200% 不變。

## 決定

聊天室仍照 [0012](0012-chat-window-expand.md)，主動展開不搶焦點。

1. 平台差異集中在 `desktop/main/platform.js`。macOS 的值不變。
2. Windows 用 `toolbar`（工具視窗）：不進 Alt+Tab。聊天室層級用 `pop-up-menu`，高過自動隱藏的工作列。
3. Windows 的預設快捷鍵是 `Control+Alt+Space`，使用者可在 `settings.json` 的 `shortcut` 改。
4. 快捷鍵註冊不到時，除了寫 log，角色的泡泡也會說是哪一組（兩個平台相同）。
5. 移動視窗一律用 `setBounds` 連大小一起設，大小由程式記住、不從視窗讀回。

## 影響

- 在看不見的獨立桌面上用真的 Electron 驗證過視窗類型、層級、五種縮放比例與快捷鍵衝突的紀錄。沒有 Live2D Core 與模型，所以角色本身、泡泡、點擊穿透與多螢幕都還沒在 Windows 實測。
- 工具視窗是否出現在每個虛擬桌面還沒實測。
- Electron 在 Windows 不處理 CTRL_BREAK，`services.stop_all` 等 3 秒後直接結束它；設定與紀錄都是當下寫檔，不會遺失。
