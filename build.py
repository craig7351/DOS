import PyInstaller.__main__

PyInstaller.__main__.run([
    "--noconfirm", "--clean", "--onefile", "--windowed",
    "--name", "按鍵精靈",
    "--exclude-module", "mss", "--exclude-module", "PIL",
    "app.py",
])
