# 以 UTF-8 输出运行 Python（Windows 控制台默认 GBK 时中文会乱码）
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
& python @args
exit $LASTEXITCODE
