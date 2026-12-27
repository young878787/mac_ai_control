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

/** 快捷鍵註冊不到時給角色畫面的訊息（當成一則失敗的結果，由泡泡顯示） */
export function shortcutNotice(shortcut) {
  return { type: 'result', command: '', ok: false, steps: [],
    replies: [`快捷鍵 ${shortcut} 無法使用（可能被其他程式占用），請用右鍵選單開聊天室，或在 settings.json 的 shortcut 換一組`] };
}
