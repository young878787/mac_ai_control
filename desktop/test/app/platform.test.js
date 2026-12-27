// 視窗與快捷鍵的平台差異，以及快捷鍵被占用時使用者看得到提示。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createController } from '../../domain/character.js';
import { shortcutNotice, windowProfile } from '../../main/platform.js';

test('macOS 維持原本的視窗類型、層級與快捷鍵', () => {
  assert.deepEqual(windowProfile('darwin'), { type: 'panel', chatLevel: 'floating', shortcut: 'Alt+Space' });
});

test('Windows 不搶 Alt+Space（視窗的系統選單），聊天室高過工作列', () => {
  assert.deepEqual(windowProfile('win32'), { type: 'toolbar', chatLevel: 'pop-up-menu', shortcut: 'Control+Alt+Space' });
});

test('快捷鍵被占用：角色的泡泡會說是哪一組', () => {
  const c = createController();
  c.handle(shortcutNotice('Control+Alt+Space'), 0);
  const [bubble] = c.snapshot(1).bubbles;
  assert.equal(bubble.kind, 'error');
  assert.match(bubble.text, /Control\+Alt\+Space.*占用/);
});
