# 港美股「五維量價共振」選股機械人 — 零基礎全自動部署教學

本指南專為**零程式基礎**使用者撰寫，只需約 **10 分鐘**，即可完全免費在 GitHub 雲端部署這套全自動選股機械人。設定完成後，電腦關機也能每天自動在港股、美股收市後掃描市場，並將符合條件的股票連同 TradingView 圖表連結推送到你的 Telegram 手機！

---

## 一、策略篩選邏輯一覽

機械人會於每個交易日收市後，掃描主要港股（恒生指數／恒生科技／恒生綜合高流動性藍籌與中型股）及主要美股（S&P 500 及 Nasdaq 100 成份股），嚴格篩選同時符合以下 **5 項共振條件** 的強勢突破股：

1. **長線多頭趨勢**：收市價 > EMA(50) 且 EMA(50) > SMA(200)
2. **價格上升動能**：當日升幅 > 0%（收市價 > 昨日收市價），且收市價 > 開市價（陽燭）
3. **突破前高阻力**：收市價 > 過去 20 個交易日（不含當日）的最高價
4. **機構放量異動**：當日成交量 ≥ 過去 20 日平均成交量的 1.5 倍
5. **突破前縮量蓄勢（VCP）**：突破前 3 個交易日的平均成交量 < 當時的 20 日平均成交量

---

## 二、第一步：建立 Telegram 機械人並獲取 Token 與 Chat ID

### 1. 向 `@BotFather` 申請 Bot Token
1. 開啟手機或電腦版 **Telegram**，在搜尋欄輸入 `@BotFather`（請認明有**藍色勾勾認證**的官方帳號）。
2. 點擊下方的 **Start（開始）**，然後傳送指令：
   ```text
   /newbot
   ```
3. BotFather 會要求你輸入機械人的**顯示名稱**（例如：`我的港美股選股助手`），直接傳送即可。
4. 接著會要求你輸入機械人的**用戶名（Username）**，必須以 `bot` 結尾且不可與他人重複（例如：`my_stock_resonance_bot`）。
5. 建立成功後，BotFather 會回覆一則訊息，裡面會有一串類似以下格式的密鑰，這就是你的 **`TELEGRAM_BOT_TOKEN`**，請先複製保存好：
   ```text
   1234567890:ABCdefGHIjklMNOpqrsTUVwxyz123456789
   ```
6. **【極重要】啟動你的機械人**：點擊 BotFather 回覆中你的機械人連結（如 `t.me/my_stock_resonance_bot`），進入對話框後務必按下下方的 **Start（開始）**（或隨便傳送一句 `Hi`）。
   > ⚠️ 如果沒有先向自己的 Bot 按 Start，Telegram 會拒絕讓 Bot 主動傳訊息給你！

### 2. 取得你的個人 Chat ID
提供兩個最簡單的方法（任選其一）：

- **方法 A（最快，10 秒搞定）**：
  1. 在 Telegram 搜尋 `@userinfobot` 並點擊 **Start**。
  2. 它會立刻回覆你的帳號資訊，其中 **`Id:`** 後面那串純數字（例如 `987654321`）就是你的 **`TELEGRAM_CHAT_ID`**。

- **方法 B（官方介面查詢，不需透過第三方 Bot）**：
  1. 確認你剛才已經對自己的新 Bot 傳送過一句 `Hi`。
  2. 在瀏覽器開啟以下網址（把 `<你的TOKEN>` 換成剛才複製的 Token，不要保留尖括號）：
     ```text
     https://api.telegram.org/bot<你的TOKEN>/getUpdates
     ```
  3. 在網頁顯示的文字中，找到 `"chat":{"id":987654321,...`，這組數字就是你的 **`TELEGRAM_CHAT_ID`**。

> 🔒 **安全提醒**：`TELEGRAM_BOT_TOKEN` 就像機械人的密碼，請勿公開分享或直接寫進程式碼裡！我們會在下方第四步放入 GitHub 的加密保險庫（Secrets）。

---

## 三、第二步：建立免費 GitHub 倉庫並上傳本專案

1. 前往 [GitHub 官網](https://github.com/) 登入帳號（沒有帳號可免費註冊）。
2. 點擊網頁右上角的 **`+`** 圖示 → 選擇 **`New repository`**。
3. 填寫倉庫設定：
   - **Repository name**：輸入 `AutoStockScreener`（或其他英文名稱）。
   - **權限設定**：建議選擇 **`Private`（私密）**（GitHub 免費方案亦包含每月 2,000 分鐘私密倉庫的 Actions 額度，本專案每天僅耗用約 2 分鐘，完全免費夠用！）。
   - 點擊最下方綠色按鈕 **`Create repository`**。
4. 上傳本專案檔案（兩種方式任選）：

   **方式一：直接用瀏覽器網頁上傳（最推薦給零基礎使用者）**
   1. 在新倉庫頁面點擊藍色文字 **`uploading an existing file`**。
   2. 將電腦資料夾中的 **`screener.py`**、**`requirements.txt`**、**`SETUP_GUIDE.md`** 拖曳進網頁中，捲到底部點擊 **`Commit changes`**。
   3. **建立雲端排程檔（重要，請手動建立以免漏掉隱藏資料夾 `.github`）**：
      - 回到倉庫主頁，點擊右上角 **`Add file`** → **`Create new file`**。
      - 在檔名欄位中完整輸入：
        ```text
        .github/workflows/daily_scan.yml
        ```
        （輸入 `/` 時 GitHub 會自動幫你建立資料夾。）
      - 用記事本打開本機的 `.github/workflows/daily_scan.yml`，全選複製並貼上到 GitHub 編輯區。
      - 點擊右上角綠色 **`Commit changes...`** 儲存。

   **方式二：如果你熟悉 Git 指令**
   ```bash
   git init
   git add .
   git commit -m "Initial commit: HK & US 5D stock screener"
   git branch -M main
   git remote add origin https://github.com/<你的GitHub帳號>/AutoStockScreener.git
   git push -u origin main
   ```

---

## 四、第三步：在 GitHub 填入機密變數（Secrets）

1. 進入你的 GitHub 倉庫頁面，點擊上方選單最右側的 **`Settings`（設定）**。
2. 在左側選單找到 **`Security`** 區塊 → 點擊 **`Secrets and variables`** → 選擇 **`Actions`**。
3. 點擊綠色按鈕 **`New repository secret`**，新增第一個變數：
   - **Name**：`TELEGRAM_BOT_TOKEN`（請確保全大寫、零空格）
   - **Secret**：貼上剛才從 `@BotFather` 拿到的 Token
   - 點擊 **`Add secret`**
4. 再次點擊 **`New repository secret`**，新增第二個變數：
   - **Name**：`TELEGRAM_CHAT_ID`
   - **Secret**：貼上剛才取得的純數字 Chat ID
   - 點擊 **`Add secret`**

完成後，你應該會在 Repository secrets 列表中看到這兩個變數。

---

## 五、第四步：手動觸發一次雲端測試

設定好 Secrets 後，馬上來驗證手機是否能順利收到推送！

1. 點擊倉庫上方的 **`Actions`** 分頁。
2. 在左側工作流程列表中，點擊 **`Daily Stock Resonance Screener`**。
3. 點擊右側的 **`Run workflow`** 下拉按鈕：
   - **選擇要手動掃描的市場**：可選 `US`（美股）、`HK`（港股）或 `BOTH`（兩者皆掃）。
   - 點擊綠色按鈕 **`Run workflow`**。
4. 等待約 **1～2 分鐘**（可重新整理頁面查看進度，綠色勾勾 ✅ 代表執行成功）。
5. 打開手機 **Telegram**，你就會收到由機械人發送的選股快報（若當日無符合條件股票，亦會收到「今日無符合共振條件股份」的確認通知），點擊股票下方的 **`📊 TradingView 圖表`** 即可一鍵看盤！

---

## 六、自動排程時間表與注意事項

設定完成後，機械人會自動依以下時間表定時運作：

| 市場 | 執行命令 | GitHub Actions 排程（UTC） | 對應香港時間（HKT） |
| :--- | :--- | :--- | :--- |
| 🇭🇰 港股收市後 | `python screener.py --market HK` | 週一至週五 `08:20` | **週一至週五 16:20** |
| 🇺🇸 美股收市後 | `python screener.py --market US` | 週一至週五 `21:30` | **週二至週六 05:30** |

### 常見問題（FAQ）
1. **為什麼實際收到訊息的時間比排程晚了 5～15 分鐘？**
   - 這是 GitHub Actions 免費版在尖峰時段的正常排隊延遲，不會影響選股結果的準確性。
2. **公眾假期休市時會怎樣？**
   - 機械人仍會正常運作並依據最近一個有效交易日進行檢查，不會報錯當機。
3. **超過 60 天沒有更新倉庫怎麼辦？**
   - GitHub 規定若倉庫連續 60 天無任何程式碼變動，可能會自動暫停定時排程（屆時 GitHub 會寄 Email 通知）。只要進入 `Actions` 分頁點一下 **`Enable workflow`** 即可立即恢復！
4. **想在自己電腦本機測試怎麼執行？**
   - 安裝依賴：`python -m pip install -r requirements.txt`
   - 掃描美股：`python screener.py --market US`
   - 掃描港股：`python screener.py --market HK`
   - （若本機未設定 `TELEGRAM_BOT_TOKEN` 與 `TELEGRAM_CHAT_ID`，結果會安全地直接顯示在終端機畫面。）
