# 按鍵精靈

Windows 桌面工具，可錄下鍵盤、滑鼠操作，之後依照時間回放。

## 啟動

安裝 Python 3.10 以上版本後，雙擊 `start.bat`。第一次啟動會在專案的 `.venv` 建立獨立環境並安裝套件，之後可直接使用。

也可以在終端機執行：

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

## 使用

- `F8`：開始／停止錄製。按下後倒數 3 秒。
- `F9`：回放目前載入的錄製。
- `F10`：緊急停止回放。
- 按「儲存」產生 `.json` 操作檔；載入 JSON 即可重播。
- 可設定回放次數、速度與每輪間隔。
- 操作清單可選取並刪除事件，也可調整所選事件與前一步之間的延遲。

## 注意

錄製期間會記下鍵盤按鍵，包括你輸入的文字。請勿在錄製時輸入密碼、私人訊息或其他不想保存的資料。檔案只寫到你選擇的位置，不會上傳。

回放會對目前前景程式送出真實滑鼠與鍵盤輸入。錄製時盡量保持相同螢幕排列、縮放比例與目標視窗位置；Windows 不允許一般權限程式對更高權限的視窗注入輸入。

## 下載與發佈

到 [Releases](https://github.com/craig7351/DOS/releases) 下載 `KeyMacro-vX.Y.Z.exe`，雙擊即可執行，不需安裝 Python。

自行打包：雙擊 `build.bat`，產出在 `dist\按鍵精靈.exe`。推送 `v*` 標籤（例如 `git tag v1.0.1 && git push origin v1.0.1`）會由 GitHub Actions 自動打包並建立 Release。
