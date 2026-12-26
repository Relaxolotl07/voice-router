# Started by the one-shot scheduled task "voice-router-hey-claude-train" (via tools\run-hidden.vbs), so the training
# lives outside any Claude session's process tree. Resumable: running it again continues where the last run stopped.
$env:PYTHONIOENCODING = 'utf-8'
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force 'C:\Users\Its4a\wake-train\run' | Out-Null
& 'C:\Users\Its4a\wake-train\.venv\Scripts\python.exe' train_hey_claude.py *>> 'C:\Users\Its4a\wake-train\run\launcher.out'
