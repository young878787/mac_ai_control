// 視窗與快捷鍵的平台差異，以及快捷鍵被占用時使用者看得到提示。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createController } from '../../domain/character.js';
import { handBackFocus, shortcutNotice, windowProfile } from '../../main/platform.js';

test('macOS 維持原本的視窗類型、層級與快捷鍵', () => {
  assert.deepEqual(windowProfile('darwin'), { type: 'panel', chatLevel: 'floating', shortcut: 'Alt+Space' });
});

test('Windows 不搶 Alt+Space（視窗的系統選單），聊天室高過工作列', () => {
  assert.deepEqual(windowProfile('win32'), { type: 'toolbar', chatLevel: 'pop-up-menu', shortcut: 'Control+Alt+Space' });
});

/** 假視窗：stack 是由前到後的可見視窗。blur 照 Chromium 在 Windows 的做法，交給順序上的下一個可見視窗 */
function fakeDesktop(focused = 'chat') {
  const top = ['chat', 'role', 'taskbar'], normal = ['chrome', 'code'], log = [];
  const d = { focused, log, top, normal };
  d.win = {
    isFocused: () => d.focused === 'chat',
    blur() { log.push('blur'); const all = [...top, ...normal]; d.focused = all[all.indexOf('chat') + 1]; },
    setAlwaysOnTop(on, level) {
      log.push(on ? `top:${level}` : 'normal');
      for (const list of [top, normal]) if (list.includes('chat')) list.splice(list.indexOf('chat'), 1);
      (on ? top : normal).unshift('chat');
    },
  };
  return d;
}

test('Windows 讓出焦點：交給使用者的 App，不是工作列或角色視窗，之後恢復置頂', () => {
  const plain = fakeDesktop();
  plain.win.blur();
  assert.equal(plain.focused, 'role');   // 直接 blur 的結果，就是要修的問題
  const d = fakeDesktop();
  handBackFocus(d.win, 'pop-up-menu', 'win32');
  assert.equal(d.focused, 'chrome');
  assert.deepEqual(d.log, ['normal', 'blur', 'top:pop-up-menu']);
  assert.equal(d.top[0], 'chat');
});

test('Windows 沒有焦點時什麼都不動', () => {
  const d = fakeDesktop('code');
  handBackFocus(d.win, 'screen-saver', 'win32');
  assert.deepEqual([d.focused, d.log], ['code', []]);
});

test('macOS 維持原本的 blur', () => {
  const d = fakeDesktop('code');
  handBackFocus(d.win, 'screen-saver', 'darwin');
  assert.deepEqual(d.log, ['blur']);
});

test('快捷鍵被占用：角色的泡泡會說是哪一組', () => {
  const c = createController();
  c.handle(shortcutNotice('Control+Alt+Space'), 0);
  const [bubble] = c.snapshot(1).bubbles;
  assert.equal(bubble.kind, 'error');
  assert.match(bubble.text, /Control\+Alt\+Space.*占用/);
});
