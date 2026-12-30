// 視窗與快捷鍵的平台差異。純函式，不 import electron，方便測試。

/**
 * type：不出現在視窗切換清單的視窗類型。macOS 的 panel 在 Windows 沒有作用，toolbar 是 Windows 的工具視窗。
 * chatLevel：聊天室的置頂層級；Windows 的 floating 會被自動隱藏的工作列蓋住。
 * shortcut：叫出輸入框的預設快捷鍵；Windows 的 Alt+Space 是每個視窗的系統選單，不搶。
 * @param {string} [platform]
 * @returns {{ type: string, chatLevel: 'floating' | 'pop-up-menu', shortcut: string }}
 */
export function windowProfile(platform = process.platform) {
  return platform === 'win32' ? { type: 'toolbar', chatLevel: 'pop-up-menu', shortcut: 'Control+Alt+Space' }
    : { type: 'panel', chatLevel: 'floating', shortcut: 'Alt+Space' };
}

/**
 * 把鍵盤焦點還給使用者原本的 App。Windows 的 blur() 是交給視窗順序上的下一個可見視窗，置頂視窗的下一個是工作列或另一個自己的視窗，
 * 所以先取消置頂（排到一般視窗的最上面，下一個就是使用者的 App）、交出去，再恢復。沒有焦點時不動，免得搶走別人的焦點。
 * @param {{ isFocused(): boolean, blur(): void, setAlwaysOnTop(flag: boolean, level?: any): void }} win
 * @param {string} level 恢復置頂時的層級
 * @param {string} [platform]
 */
export function handBackFocus(win, level, platform = process.platform) {
  if (platform !== 'win32') { win.blur(); return; }
  if (!win.isFocused()) return;
  win.setAlwaysOnTop(false);
  win.blur();
  win.setAlwaysOnTop(true, level);
}

/** 快捷鍵註冊不到時給角色畫面的訊息（當成一則失敗的結果，由泡泡顯示） */
export function shortcutNotice(shortcut) {
  return { type: 'result', command: '', ok: false, steps: [],
    replies: [`快捷鍵 ${shortcut} 無法使用（可能被其他程式占用），請用右鍵選單開聊天室，或在 settings.json 的 shortcut 換一組`] };
}
