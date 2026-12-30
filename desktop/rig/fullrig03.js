// RushiaHD（runtime-fullrig03）的 profile：名稱都照契約（rig/contract.js 的約定名稱就是這個模型的），只需要版面，以及動作詞庫檢查器要知道的參數（gestureOnly、locked、mouth）。
export default {
  layout: { region: { x: 380, y: 0, w: 1280, h: 2048 }, height: 420, headFraction: 0.30 },   // region＝模型座標中的「全身」範圍；height＝出場時模型高度（px）；headFraction＝模型頂端往下這個比例內算「頭部」
  gestureOnly: ['ParamArmLChange', 'ParamArmRChange', 'ParamArmLB2', 'ParamArmRB2'],   // 手臂圖層切換：手勢用過一次之後每幀都會蓋回去，寫在動作檔無效
  locked: ['ParamSeamBake'],   // 接縫烘焙，不是給動作用的
  mouth: ['ParamMouthForm'],   // 嘴角形狀：只動這個時移動的部位算臉，不算身體動作
};
