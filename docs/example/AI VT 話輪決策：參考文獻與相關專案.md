# AI VT 話輪決策：參考文獻與相關專案

> 搭配 `claude/AI VT 話輪決策規格（插話與沉默）.md` 使用。
> 每筆都標註「對我們的用途」。★ = 優先閱讀或可以直接拿來用。

---

## A. 綜述與理論基礎

| | 文獻 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | Skantze (2021). Turn-taking in Conversational Systems and Human-Robot Interaction: A Review. *Computer Speech & Language* 67. doi:10.1016/j.csl.2020.101178 | 輪替研究總綜述：理論、多模態線索、話輪結束偵測、打斷處理 | 入門必讀，建立整體觀念 |
| | Turn-Taking Modelling in Conversational Systems: A Review of Recent Advances (2025, *Technologies* 13(12):591, MDPI) https://www.mdpi.com/2227-7080/13/12/591 | 近年進展；提醒單純的啟發式規則雖然能減少打斷，卻可能造成不自然的延遲 | 補足 2021 年之後的新方法 |
| | A Survey of Full-Duplex Spoken Dialogue Systems: Architectural Hierarchy, Interaction Ontology, and Decision State Machine (2026) https://arxiv.org/abs/2606.19453 | IDLE／LISTEN／SPEAK／WAIT／DUAL 狀態機，含觸發條件表 | 生命週期與狀態機設計參考 |
| | WavChat: A Survey of Spoken Dialogue Models (2024) https://arxiv.org/abs/2411.13577 | 雙工概念、話輪偵測與預測的區別、附和的定義 | 名詞定義查詢 |

## B. 輪替線索與插話類型（語言學、語音學）

| | 文獻 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | Gravano & Hirschberg (2011). Turn-taking cues in task-oriented dialogue. *Computer Speech & Language* 25(3). | 交出、保留、邀請附和三類線索；線索越多，接話機率越高（線性），附和機率呈二次方上升 | 動機分數「特徵加總」的理論依據 |
| | Gravano & Hirschberg (2012). A Corpus-Based Study of Interruptions in Spoken Dialogue. Interspeech. | 插話會在哪裡發生、插話前後的語調特徵；區分合作型與競爭型插話 | 插話時機點與插話子類型 |
| ★ | Interruption handling for conversational robots (2025) https://arxiv.org/abs/2501.01568 | 把使用者插話分成合作附和、合作協助、合作澄清、破壞型四類，並分別處理；實機成功處理 93.69% 的使用者插話 | 規格第 2 節插話子類型、第 8 節被打斷處理 |
| | Hilton (2016). Interspeech. 搶話重疊的感知實驗（500 名受試者） | 音高、音量越突出的重疊，越容易被聽成搶話 | 插錯偵測（使用者提高音量繼續講） |
| | AAMAS 2016：代理人之間的插話類型與策略 https://ifmas.csc.liv.ac.uk/Proceedings/aamas2016/pdfs/p911.pdf | 插話類型（重疊量、話是否講完）與策略（破壞型或合作型）會影響觀眾對代理人態度、投入程度的感知 | 個性參數：插話風格會塑造角色印象 |
| | Disney Research：代理人被使用者打斷時的策略研究 https://la.disneyresearch.com/wp-content/uploads/main-4-1.pdf | 忽略、讓出、先回應再回原話題等策略，會顯著影響人們歸給代理人的個性與互動樂趣 | 被打斷策略要配合角色設定 |
| | Conversational RuBERT for Detecting Competitive Interruptions (2024) https://arxiv.org/abs/2407.14940 | 從 ASR 文字分類合作型或競爭型插話 | 被打斷類型判斷可以參考的小模型做法 |

## C. 插錯、出醜效應與修復

| | 文獻 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | Mirnig et al. (2017). To Err Is Robot: How Humans Assess and Act toward an Erroneous Social Robot. *Frontiers in Robotics and AI* 4:21. doi:10.3389/frobt.2017.00021 | 故意讓 NAO 機器人出錯：受試者明顯更喜歡會出錯的機器人，且不覺得它比較笨或比較不像人；人對錯誤常見的反應是笑和轉移視線 | 「冒失度」與插錯機制的理論依據；笑聲可當作「插錯可接受」的訊號 |
| ★ | Axelsson, Spitale & Gunes (2024). 機器人健康教練的對話修復策略設計 https://arxiv.org/abs/2401.03794 | 直接研究「語音處理誤判使用者講完了，所以機器人打斷使用者」的情境，以及如何修復 | 插錯修復語句設計 |
| | The Robot That Showed Remorse: Repairing Trust with a Genuine Apology（Twente） | 帶有懊悔表現的道歉，修復信任的效果最好 | 修復時搭配 Live2D 表情，比只說抱歉有效 |
| | Romeo et al. (2025). The Effect of Voice and Repair Strategy on Trust Formation and Repair in HRI. *ACM THRI* 14(2). | 聲音與修復策略（解釋、承諾等）對信任的影響 | 修復語句的語氣選擇 |

## D. 主動發話與「該不該說話」（LLM 時代）

| | 文獻 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | Liu et al. (2025). Proactive Conversational Agents with Inner Thoughts. CHI 2025. https://arxiv.org/abs/2501.00383 ；套件 `pip install thoughtful-agents` | AI 持續產生內在想法，用「內在動機」評分決定是否說出來 | 動機分數的概念來源 |
| | Patel et al. (2025). DiscussLLM: Teaching LLMs When to Speak. https://arxiv.org/abs/2508.18167 | 訓練模型在不需要介入時輸出沉默 token | 「沉默」是一個正式的動作 |
| | Bhagtani et al. (2026). Speak or Stay Silent: Context-Aware Turn-Taking in Multi-Party Dialogue. https://arxiv.org/abs/2603.11409 | 每次停頓都決定該說話還是保持安靜 | 結算點決策的對照研究 |
| | Eckhaus et al. (2025). Time to Talk: LLM Agents for Asynchronous Group Communication in Mafia Games. https://arxiv.org/abs/2506.05309 | 生成器（說什麼）與排程器（何時說）分開 | 與我們「動作層／內容層分離」的架構一致 |
| | Mao et al. MUCA: Multi-User Chat Assistant. https://arxiv.org/abs/2401.04883 | 群聊三問：說什麼、何時回、回誰 | 之後做直播或多人聊天室時參考 |
| | Beyond What to Say: Proactive Utterance Timing with Inner Thoughts for Werewolf Agents (2026) https://arxiv.org/abs/2610.32107 | Inner Thoughts 應用在狼人殺；1–5 分動機評分提示詞 | 動機評分的實作範例 |

## E. 話輪偵測模型與工具（可以直接用）

| | 專案 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | **Pipecat Smart Turn v3** https://github.com/pipecat-ai/smart-turn | 開源（BSD-2），直接吃 PCM 音訊、會看語調；支援 23 種語言；int8 ONNX 約 8MB；官方測得推論約 65ms | 規格第 3 節的 `p_end` 來源，**首選** |
| | TEN Turn Detection https://github.com/TEN-framework/ten-turn-detection | 文字三分類（finished／unfinished／wait），中英雙語，7B 模型 | wait 類的設計參考；模型太重 |
| | Voice Activity Projection (VAP)：Ekstedt & Skantze (2022) https://arxiv.org/abs/2205.09812 ；即時版 Inoue et al. (2024) https://arxiv.org/abs/2401.04868 ；多語言版（含中文）https://arxiv.org/abs/2403.06487 | 連續預測未來 2 秒誰會說話；能辨識交出、保留、附和、打斷；可在 CPU 即時跑 | 進階版：同時預測附和與插話時機 |
| | Skantze & Irfan (2025). Applying General Turn-taking Models to Conversational HRI. https://arxiv.org/abs/2501.08946 | TurnGPT＋VAP 實際裝進機器人，明顯降低延遲與打斷 | VAP 落地範例 |
| | AssemblyAI Streaming Turn Detection（商用） | 停頓時結合聲音與語意判斷是否講完；數字或電話號碼講到一半時保持開啟 | 商用對照組 |

## F. 全雙工對話模型（端到端）

| | 專案 | 重點 | 對我們的用途 |
|---|---|---|---|
| ★ | Moshi（Kyutai）https://github.com/kyutai-labs/moshi ；論文 https://arxiv.org/abs/2410.00037 | 第一個即時全雙工語音大模型；同時建模使用者與自己兩條音訊流；實測延遲約 200ms；有 MLX 版可在 Mac 跑 | 體驗「天生會插話」的模型；之後評估是否走端到端 |
| | Duplex Conversation（阿里，KDD 2022）https://arxiv.org/abs/2205.15060 | 使用者狀態偵測、附和選擇、插話偵測三個子任務 | 模組化設計對照 |
| | MoshiRAG https://github.com/kyutai-labs/moshi-rag | 全雙工前端持續對話，後端非同步查資料 | 與我們「快慢雙軌」的思路相同 |

## G. 評測基準（衡量插話、附和、沉默做得好不好）

| | 基準 | 評什麼 | 對我們的用途 |
|---|---|---|---|
| ★ | Full-Duplex-Bench v1（台大李宏毅團隊等）https://arxiv.org/abs/2503.04721 ；程式碼 https://github.com/DanielLin94144/Full-Duplex-Bench | 停頓處理、附和、順暢接話、使用者打斷 | 規格第 12 節指標 1–4 |
| | Full-Duplex-Bench v1.5 https://arxiv.org/abs/2507.23159 | 重疊情境：使用者打斷、使用者附和、使用者跟別人講話、背景人聲；量測停止延遲與回應延遲 | 直播情境很重要（觀眾、背景聲） |
| | Full-Duplex-Bench v2（ACL 2026）https://arxiv.org/abs/2510.07838 | 多輪任務，由自動考官即時互動評分；含重疊後的修復 | 長對話測試 |
| ★ | Talking Turns（ICLR 2025，CMU／Apple）https://arxiv.org/abs/2503.01174 | 用訓練好的輪替預測模型當評審；同時評估模型能不能預測接話、附和、插話事件 | 自動評估「插話時機」的方法，可以借來評自己的系統 |
| | FLEXI https://arxiv.org/abs/2509.22243 | 多種全雙工情境，含開源與商用系統 | 補充對照 |
| | IHBench https://arxiv.org/abs/2606.19595 | 被打斷後的恢復能力 | 第 8 節被打斷處理的測試 |

---

## 建議閱讀順序

1. Skantze 2021 綜述（建立觀念）
2. Gravano & Hirschberg 2011（線索與計分）
3. Inner Thoughts（動機）
4. Mirnig 2017 ＋ Axelsson 2024（插錯與修復）
5. Smart Turn README（動手實作）
6. Full-Duplex-Bench ＋ Talking Turns（怎麼評測）
