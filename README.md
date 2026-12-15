# Teams 即時翻譯字幕（Windows）

把電腦**正在播放的聲音**（Teams、Zoom、Meet、YouTube 都可以）即時辨識、翻譯，用一個永遠置頂的半透明字幕視窗顯示。

```
喇叭／耳機的聲音 → 依停頓自動切句
  → 主要：Google Gemini（一次完成聽寫＋翻譯）
  → 備援：本機 Whisper 聽寫 → Claude 翻譯
→ 浮動字幕
```

- **自動判斷語言**：講中文就直接顯示繁體中文字幕（簡體也會自動轉成繁體）；講英文、日文等其他語言，就顯示原文和繁體中文翻譯
- **中英夾雜**：以中文為主、夾雜英文單字的句子（例如「這個 project 的 deadline 是下週」）當中文顯示，英文單字保留原文；以英文為主的句子才翻譯
- **自動切換**：Google 額度用完（每分鐘或每日）、金鑰錯誤或連不上時，自動改用 Claude，那一句不會漏掉；Google 恢復後自動切回
- **金鑰輪替**：可以填多把 Google 金鑰，輪流使用；某一把用完就跳過它，全部用完才換 Claude
- 戴耳機也可以，在選單直接切換錄音裝置
- 分享螢幕時，**別人看不到這個字幕視窗**
- 每場會議自動存一份「原文＋翻譯」記錄（`transcripts` 資料夾）
- 只翻譯別人的聲音（喇叭輸出），不會錄到你自己的麥克風

---

## 1. 安裝 Python（不需要管理者權限）

1. 到 <https://www.python.org/downloads/windows/> 下載 **Python 3.12 或 3.13** 的 Windows installer (64-bit)（至少要 3.11）
2. 安裝畫面上：
   - **取消勾選**「Use admin privileges when installing py.exe」
   - **勾選**「Add python.exe to PATH」
   - 按「Install Now」。這樣會裝在你自己的使用者資料夾，不會跳出管理者權限視窗
3. 也可以直接從 Microsoft Store 安裝「Python 3.12」，同樣不需要管理者權限

> 如果公司完全不能裝 Python，請看第 7 節：在別台電腦打包成 `.exe`，再複製過來用。

## 2. 準備 API 金鑰

| 服務 | 去哪裡申請 | 金鑰開頭 |
|---|---|---|
| Google（主要） | Google AI Studio：<https://aistudio.google.com> →「Get API key」 | `AIza` |
| Claude（備援） | Claude Console：<https://platform.claude.com> →「API keys」 | `sk-ant-` |

只填 Google 也能用，但 Google 額度用完時就沒有備援。

## 3. 第一次執行

1. 把整個資料夾放到**本機**（例如「文件」）。放在網路磁碟也能用，但第一次安裝會比較慢
2. 先雙擊一次 **`start.bat`**。安裝完成後會自動產生 `config.json` 並用記事本打開
3. 在 `config.json` 填入你的金鑰後存檔：
   ```json
   "google_api_keys": [
     "AIza...第一把",
     "AIza...第二把"
   ],
   "anthropic_api_keys": [
     "sk-ant-..."
   ],
   ```
   只有一把就寫一行；不用 Claude 的話維持 `[]` 即可。**注意逗號**：清單裡每把金鑰之間要有逗號，最後一把後面不要有逗號
4. 再雙擊一次 **`start.bat`**，畫面下方就會出現字幕視窗

- 第一次安裝約 3～10 分鐘，畫面會一直顯示下載進度。環境裝在 `%LOCALAPPDATA%\TeamsTranslator`，不需要管理者權限
- 之後每次只要雙擊 `start.bat`，幾秒內就會開啟
- **更新程式時**：把新版檔案覆蓋到同一個資料夾即可，你的 `config.json`（金鑰）不會被蓋掉。`start.bat` 會自動補裝新版需要的套件

**先測試**：打開任何一部英文 YouTube 影片，字幕視窗應該就會開始出現翻譯。

> 如果之前的版本在資料夾裡留下 `.venv` 資料夾，可以直接刪掉，新版不再使用它。

## 4. 自動切換和金鑰輪替

字幕視窗左上角會顯示目前用的服務：

| 顯示 | 意思 |
|---|---|
| `Google（2/2 把金鑰可用）` | 正常，兩把 Google 金鑰輪流用 |
| `Google（1/2 把金鑰可用）` | 有一把額度用完，暫時只用另一把 |
| `Claude［Google 每分鐘額度用完，14:03:12 自動切回］` | Google 全部暫停，改用 Claude，到時間自動切回 |
| `本機 Whisper（外語不翻譯）［…］` | Google 和 Claude 都暫停，只用電腦上的 Whisper：中文照常顯示，外語只顯示原文（前面標 `[EN 未翻譯]`） |
| `・準確 Pro`／`・準確 Flash` | 目前用的 Google 模型。Pro 額度用完時，同一把金鑰會先改用 Flash，不用馬上換到 Claude |

**使用順序（以準確為優先）**：

1. **Google 大模型**（Pro，準確模式）：直接聽錄音，聽寫和翻譯一次完成，最準
2. Pro 額度用完 → 同一把金鑰改用 **Google Flash**
3. Google 全部用完 → **Claude Opus**：電腦上的 Whisper 聽寫，外語交給 Claude 翻譯（中文直接顯示，不呼叫 Claude）
4. Claude 也用完 → **只用電腦上的 Whisper**（`medium` 模型、高準確度設定）：不用網路、不花錢，但外語沒辦法翻譯
5. 前面的服務恢復後，自動切回

切換規則：

| 狀況 | 處理方式 |
|---|---|
| Google 每分鐘額度用完 | 那把金鑰暫停約 1 分鐘（依 Google 回傳的等待時間） |
| Google 每日額度用完 | 那把金鑰暫停，每 30 分鐘自動再試一次 |
| 某個模型不能用（找不到、已停用、不開放給你的金鑰） | **只停用那個模型**，同一把金鑰自動改用下一個（其他 Pro → Flash → Flash-Lite），字幕視窗會顯示改用哪一個。這把金鑰所有模型都不能用，才換到 Claude |
| 金鑰錯誤 | 那把金鑰這次執行都不再用，並顯示錯誤 |
| Google 太忙（503）、網路斷一下 | 先等 1 秒用同一個模型再試；還是不行就暫時改用其他 Google 模型，全部都不行才換到 Claude，大約 15 秒後自動切回 Google |
| 所有服務暫時都不能用 | 這一句先等幾秒再試，不會馬上丟掉；**等超過 20 秒的舊句子會略過**，讓字幕追上現在講的內容（字幕視窗會顯示提示） |

⚠ **多把 Google 金鑰要來自不同的 Google Cloud 專案**才會增加額度：Google 的額度是以「專案」計算，同一個專案建立的多把金鑰共用同一份額度。使用前請自行確認 Google 的使用條款。

**關於 Claude 備援**：Claude 不能直接聽聲音，所以切到 Claude 時，程式會先用電腦上的 Whisper 模型把聲音聽寫成文字，再交給 Claude 翻譯。

- 第一次啟動時會在背景下載 Whisper 模型（`medium` 約 1.5 GB，放在 `%LOCALAPPDATA%\TeamsTranslator\models`），之後不用再下載。下載完成前不會用它（字幕不會卡住等下載），會繼續等 Google 恢復
- 用電腦的 CPU 計算，`medium` 比較準但比較慢（每句大約 1～5 秒，看電腦速度）；舊電腦太慢的話，可以把 `whisper_model` 改成 `small`、`whisper_beam_size` 改成 `1`

## 5. 戴耳機（包括藍牙耳機）

程式抓的是「送到輸出裝置的聲音」，所以戴耳機一樣能翻譯，只要選對裝置：

- 在字幕視窗按 **右鍵 → 錄音裝置（喇叭／耳機）**，選你的耳機
- 選好的裝置會記住，下次開啟不用再選

⚠ **藍牙耳機**：Teams 通話時，藍牙耳機通常會切到「Headset」或「Hands-Free」那個裝置，而不是「Headphones／Stereo」。如果沒有字幕，試試名稱裡有 *Headset* 或 *Hands-Free* 的那一個。

**怎麼判斷選對了**：有人講話時，字幕視窗左上角會從「○ 聆聽中」變成綠色的「● 有人在講話」。一直沒有變，就是裝置選錯了。

## 6. 操作與設定

| 動作 | 功能 |
|---|---|
| 拖曳視窗 | 移動位置 |
| 拖曳右下角 ◢ | 調整大小 |
| 雙擊視窗 | 顯示或隱藏原文 |
| 右鍵 | 選單：錄音裝置、**使用順序（Google 優先／Claude 優先）**、**Google 模型（Pro／Flash／Flash-Lite）**、**Claude 模型（Opus／Sonnet／Haiku）**、**自動校正（開／關）**、字體大小、透明度、暫停、清除、開啟會議記錄、**複製錯誤訊息**、結束 |
| 右上角 ✕ | 結束 |

**會議中覺得字幕不準，可以直接切換**：按右鍵選「使用順序」「Google 模型」「Claude 模型」，下一句就生效，不用重開，選的設定也會記住。狀態列會顯示目前用的服務和模型，例如 `Google・Pro`、`Claude・Opus`。

`config.json` 常用設定：

| 設定 | 說明 |
|---|---|
| `source_language` | 預設 `""`＝**自動偵測**：中文直接顯示字幕，其他語言翻成繁體中文。如果會議一定只講某一種外語，可以填 `en`（英文）、`ja`（日文）、`ko`（韓文）…讓辨識更準。**會議有人講中文時，不要填 `en`**，否則中文會被當成英文辨識，字幕會亂掉 |
| `glossary` | 專有名詞、人名、產品名，例如 `["Kubernetes", "Jira"]` |
| `target_language` | 翻成什麼語言，預設「繁體中文（台灣用語）」 |
| `provider_order` | 使用順序，預設 `["google", "claude"]`。改成 `["claude", "google"]` 就變成 Claude 優先 |
| `recognition_mode` | 預設 `accurate`（準確，用 Pro 大模型）；`fast`＝快速、便宜（Flash-Lite）。也可以在字幕視窗右鍵直接切換，下一句就生效 |
| `google_model` | 快速模式的模型，預設 `gemini-3.1-flash-lite`。你的金鑰不能用時，程式會自動挑一個能用的 |
| `google_model_accurate` | 準確模式和自動校正用的模型。預設 `"pro"`＝**自動挑你的金鑰能用的最新 Pro 模型**；也可以填完整名稱，例如 `"gemini-3.8-flash"`（比較快、比較便宜） |
| `google_model_backup` | Pro 額度用完時，同一把金鑰先改用的模型。預設 `"flash"`＝自動挑最新的 Flash |
| `auto_correct` | 預設 `true`：**自動校正**。字幕一樣先即時出現，之後每 3～5 句，程式會把這幾句的錄音（加上前面已確定的句子當前後文）交給準確模式的模型重聽一次，修正同音字、斷句和專有名詞，字幕大約晚 3～8 秒換成修正後的版本，會議記錄存的也是修正後的版本。會多用約 3～4 成的 Google 額度；不需要可以在右鍵選單關掉。校正出錯（例如準確模型額度用完）只會暫停校正，**即時字幕不受影響** |
| `google_thinking_level` | 預設 `minimal`（最快）。模型不支援時程式會自動拿掉這個設定 |
| `claude_model` | Claude 模型，預設 `claude-opus-5-5`（翻譯品質好）。想省錢可以改成 `claude-sonnet-5-5` 或 `claude-haiku-5-5` |
| `whisper_model` | 備援用的本機語音模型：`tiny`／`base`／`small`／`medium`（預設，最準） |
| `whisper_beam_size` | 本機辨識的搜尋寬度，預設 `5`（較準）；`1` 最快 |
| `local_fallback` | 預設 `true`：Google 和 Claude 都不能用時，改用只靠電腦的 Whisper |
| `end_silence_sec` | 停頓多久算一句結束，預設 0.8 秒。字幕太慢可以調小；句子常被切斷、辨識不準就調大（例如 1.0） |
| `hide_from_screen_share` | `true`：分享螢幕時別人看不到字幕視窗 |

**費用參考**（以各家官網目前價格為準）：
- Google：免費額度內不用錢；超過後依 Google 的價格計費
- Google Pro：比 Flash 貴、也比較慢（字幕大約晚 1～3 秒出現）。**免費額度通常比 Flash 少很多**，用完時程式會自動改用 Flash，所以不會斷
- Claude：只有在備援、而且講的不是中文時才會用到（中文直接顯示，不用翻譯）。預設的 `claude-opus-5-5`（每百萬 token 輸入 US$4／輸出 US$20）每一句約 US$0.005，全英文會議備援一整個小時大約 US$2～3
- 本機 Whisper：不用錢

## 7. 不裝 Python：打包成單一 `.exe`

在**任何一台有 Python 3.11 以上的電腦**（例如家裡的電腦）：

1. 雙擊 **`build_exe.bat`**，等它跑完
2. 把產生的 `dist\TeamsTranslator.exe` 和 `config.json` 一起複製到公司電腦的同一個資料夾
3. 雙擊執行

> 公司如果有 AppLocker 或防毒軟體，可能會擋下沒有數位簽章的 `.exe`。這時只能請 IT 協助。

## 8. 常見問題

**出現紅色錯誤訊息，或一直顯示「設定錯誤」**
→ 新版會自動修正常見問題（模型不支援某個設定、模型名稱不能用）。還是有問題的話，在字幕視窗按右鍵 →「複製錯誤訊息」，把內容貼給 Claude 看。錯誤也會存在 `%LOCALAPPDATA%\TeamsTranslator\errors.log`。

**講了很多話，只出現一兩句字幕，後面都沒有**
→ 舊版的問題：Google 暫時忙線（503）時改用 Claude 備援，但備援要用的本機 Whisper 模型還在背景下載，所有句子都卡在那裡等。新版已修正：模型還沒準備好就不等它、Google 恢復後立刻切回、跟不上時略過太舊的句子。請更新到最新版（重新下載 `live_translator.py` 覆蓋即可，`config.json` 不用動）。

**中文字幕不夠準**
→ 0. 確認右鍵選單的「自動校正」有勾（預設有勾）：每一句會再用準確模型、帶著前後文重聽一次。1. 右鍵 →「辨識模式：準確」。2. 常出現的人名、產品名、專有名詞加進 `glossary`。3. 句子常被切斷的話，把 `end_silence_sec` 調大到 `1.0`。4. 確認狀態列顯示「準確 Pro」；如果一直是「準確 Flash」，代表 Pro 的額度常常用完，可以加第二把 Google 金鑰（要不同的 Google Cloud 專案），或為 Google 帳號開啟付費。5. 狀態列是「Claude」或「本機 Whisper」時，中文是電腦上的 Whisper 聽寫的，準確度會比 Google 差。

**多人同時講話時錯很多**
→ 這是這種做法的極限：程式錄到的是電腦播出來的**混在一起的一個聲音**，兩個人同時講話時，任何語音模型都很難分開（Teams 內部每個人是分開的聲音，但外部程式拿不到）。只有一個人講的時候會準很多。可以做的是：開自動校正、把人名和專有名詞加進 `glossary`。如果需要更高的準確度，可以考慮專門的語音辨識服務（例如 Azure Speech 或 Google Cloud Speech 的台灣華語模型），不過要另外申請帳號，也要另外付費。

**想要更準，可以換更強的模型嗎？**
→ 新版預設就是 Google 能用的最新 Pro 模型，Claude 用 Opus，本機 Whisper 用 `medium`。想省錢或要字幕快一點，可以在右鍵選單改成「快速」，或把 `google_model_accurate` 改成 `"gemini-3.8-flash"`。

**中文語音顯示中文字幕會用掉額度嗎？**
→ 用 Google 時會：聽寫本身就是 Google 做的，每一句算一次呼叫，只是省掉翻譯那一步。備援時中文只用電腦上的 Whisper 聽寫，不會呼叫 Claude，所以不花錢。

**中文被顯示成英文、字幕亂七八糟**
→ `config.json` 的 `source_language` 要是 `""`（自動偵測）。新版啟動時會自動把舊的 `"en"` 改成自動偵測。

**左上角一直是「○ 聆聽中」，沒有字幕**
→ 錄音裝置選錯了，請看第 5 節。也可以雙擊 `list_devices.bat` 看所有裝置。

**`start.bat` 顯示 `[ERROR]`**
→ 照畫面上的訊息處理。想完全重裝，就刪掉 `%LOCALAPPDATA%\TeamsTranslator\venv` 再執行一次 `start.bat`（在檔案總管網址列貼上 `%LOCALAPPDATA%\TeamsTranslator` 就能打開）。

**出現「config.json 格式有錯」**
→ 新版會自動修好常見的錯誤（金鑰沒加引號、用了中文輸入法的引號或逗號、少逗號、多逗號），原本的檔案會備份成 `config.broken-日期.json`。從網頁複製金鑰時常夾帶看不見的字元（記事本看不出來），新版也會自動去掉。真的修不好時，程式會逐行救回看得懂的設定、從檔案裡找出所有金鑰，重新整理一份設定檔；連這樣都不行，畫面會顯示是哪一行出錯（金鑰會遮起來，看不見的字元會標成「⟨隱藏字元⟩」）。正確寫法：`"google_api_keys": ["AIza第一把", "AIza第二把"],`，引號和逗號都要半形。

**出現「Google API 金鑰錯誤」或「Claude API 金鑰錯誤」**
→ 檢查 `config.json` 裡的金鑰有沒有貼完整、前後有沒有多餘的空白。

**出現「本機語音模型載入失敗」**
→ 公司網路可能擋住了模型下載（huggingface.co）。可以在家裡的網路先執行一次讓它下載完成，之後就不用再下載。

**出現「連不上 Google」或「連不上 Claude」**
→ 公司防火牆可能擋住了 API。如果公司有 Proxy，可以先設定環境變數再執行：
```bat
set HTTPS_PROXY=http://你的proxy位址:埠號
start.bat
```
程式已經會改用 Windows 的憑證庫，公司有 SSL 檢查時通常也能連線。

**安裝套件時失敗（公司 Proxy）**
```bat
"%LOCALAPPDATA%\TeamsTranslator\venv\Scripts\python.exe" -m pip install -r requirements.txt --proxy http://你的proxy位址:埠號
echo ok> "%LOCALAPPDATA%\TeamsTranslator\venv\installed-v2.txt"
```

**某些名詞一直翻錯**
→ 加進 `glossary`。

**程式突然關閉**
→ 錯誤內容會存在 `%LOCALAPPDATA%\TeamsTranslator\error.log`。

## 隱私提醒

會議聲音會送到 Google，備援時文字會送到 Anthropic（Claude）。如果是機密會議，請先確認公司政策是否允許。

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `start.bat` | 啟動（第一次會自動安裝） |
| `config.json` | 設定和 API 金鑰（第一次執行時自動產生，更新時不會被蓋掉） |
| `live_translator.py` | 主程式 |
| `list_devices.bat` | 列出可以錄的輸出裝置 |
| `build_exe.bat` | 打包成單一 `.exe` |
| `transcripts\` | 會議記錄 |
