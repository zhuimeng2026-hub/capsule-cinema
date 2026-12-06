"""Access installed Windows voices through the local System.Speech engine."""

import json
import shutil
import subprocess
from pathlib import Path


def _system_speech(script: str, payload: dict | None = None) -> str:
    powershell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
    if not powershell:
        raise RuntimeError("Windows System.Speech needs Windows PowerShell")
    result = subprocess.run(
        [
            powershell, "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference = 'Stop'; "
            "[Console]::InputEncoding = [Console]::OutputEncoding = "
            "[System.Text.UTF8Encoding]::new($false); "
            "Add-Type -AssemblyName System.Speech; "
            "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"try {{ {script} }} finally {{ $synth.Dispose() }}",
        ],
        input=json.dumps(payload or {}, ensure_ascii=True),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode:
        raise RuntimeError("Windows System.Speech could not use the selected voice. Check that speech synthesis is available to the MCP process.")
    return result.stdout


def installed_voices() -> list[dict]:
    result = _system_speech(
        "$voices = @($synth.GetInstalledVoices() | Where-Object Enabled | ForEach-Object { "
        "@{name=$_.VoiceInfo.Name; language=$_.VoiceInfo.Culture.TwoLetterISOLanguageName} }); "
        "ConvertTo-Json -InputObject $voices -Compress"
    )
    return json.loads(result)


def synthesize(text: str, voice: str, output: Path) -> None:
    _system_speech(
        "$inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
        "$synth.SelectVoice($inputData.voice); "
        "$synth.SetOutputToWaveFile($inputData.output); "
        "$synth.Speak($inputData.text)",
        {"voice": voice, "output": str(output), "text": text},
    )
