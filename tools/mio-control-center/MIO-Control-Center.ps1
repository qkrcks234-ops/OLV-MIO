#requires -Version 5.1
$ErrorActionPreference = "Stop"

# Always relaunch the Control Center elevated so it can inspect and stop services
# that were started by older, non-elevated launchers.
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object -TypeName System.Security.Principal.WindowsPrincipal -ArgumentList $identity
$isAdministrator = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdministrator) {
    try {
        $powershellExe = Join-Path $PSHOME "powershell.exe"
        $quotedScriptPath = '"' + $PSCommandPath + '"'
        $elevatedArguments = "-NoLogo -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File $quotedScriptPath"
        Start-Process -FilePath $powershellExe -ArgumentList $elevatedArguments -WorkingDirectory $PSScriptRoot -Verb RunAs | Out-Null
        exit 0
    } catch {
        Write-Host "관리자 권한 실행이 취소되었거나 실패했습니다: $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
}

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName System.Xaml
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
trap {
    $detail = ($_ | Out-String)
    try { Add-Content -LiteralPath (Join-Path $PSScriptRoot "startup-error.log") -Value $detail -Encoding UTF8 } catch {}
    [void][System.Windows.MessageBox]::Show($detail, "MIO Control Center 오류")
    break
}

$script:Root = $PSScriptRoot
$script:ConfigPath = Join-Path $script:Root "config.json"
$script:LogDir = Join-Path $script:Root "logs"
New-Item -ItemType Directory -Path $script:LogDir -Force | Out-Null

$script:DefaultConfig = [ordered]@{
    ProjectRoot           = "C:\Users\Public\AI\Open-LLM-VTuber-Web-dev"
    PythonExe             = "C:\Users\Public\AI\Open-LLM-VTuber\.venv\Scripts\python.exe"
    MioBackendScript      = "backend-appearance-dev\run_mio_dev.py"
    MioPort               = 12394
    MioUrl                = "http://127.0.0.1:12394/?live2dAppearanceDebug=1"
    AsrEnabled            = $true
    OllamaExe             = "ollama"
    OllamaPort            = 11434
    OllamaModel           = "gemma4:12b"
    GptSovitsRoot         = "C:\Users\Public\AI\GPT-SoVITS"
    GptSovitsPort         = 9880
    OlvDesktopAppPath     = ""
    OlvDesktopAppArgs     = ""
    CloseToTray           = $true
}

$script:Config = [ordered]@{}
foreach ($key in $script:DefaultConfig.Keys) { $script:Config[$key] = $script:DefaultConfig[$key] }

if (Test-Path -LiteralPath $script:ConfigPath) {
    try {
        $saved = Get-Content -LiteralPath $script:ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($property in $saved.PSObject.Properties) {
            $script:Config[$property.Name] = $property.Value
        }
        # Migrate values saved by the earlier build, which mislabeled the OLV app as a pet app.
        if ([string]::IsNullOrWhiteSpace([string]$script:Config.OlvDesktopAppPath) -and
            $saved.PSObject.Properties.Name -contains "PetAppPath") {
            $script:Config.OlvDesktopAppPath = [string]$saved.PetAppPath
        }
        if ([string]::IsNullOrWhiteSpace([string]$script:Config.OlvDesktopAppArgs) -and
            $saved.PSObject.Properties.Name -contains "PetAppArgs") {
            $script:Config.OlvDesktopAppArgs = [string]$saved.PetAppArgs
        }
        if ($script:Config.Contains("PetAppPath")) { $script:Config.Remove("PetAppPath") }
        if ($script:Config.Contains("PetAppArgs")) { $script:Config.Remove("PetAppArgs") }
    } catch {
        [System.Windows.MessageBox]::Show(
            "config.json을 읽지 못했습니다. 기본값으로 실행합니다.`n$($_.Exception.Message)",
            "MIO Control Center",
            [System.Windows.MessageBoxButton]::OK,
            [System.Windows.MessageBoxImage]::Warning
        ) | Out-Null
    }
}

$script:Managed = @{}
$script:CurrentPage = "Dashboard"
$script:PendingMioStartAt = $null
$script:Window = $null
$script:Timer = $null
$script:NotifyIcon = $null
$script:TrayIconImage = $null
$script:Application = $null
$script:AllowExit = $false
$script:LogOffsets = @{}
$script:LogBuffers = @{}
$script:LogCarry = @{}

function Get-LogPath([string]$Name) {
    Join-Path $script:LogDir $Name
}

function Write-Log {
    param(
        [string]$Message,
        [ValidateSet("INFO","WARN","ERROR","SUCCESS")][string]$Level = "INFO"
    )
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format "HH:mm:ss"), $Level, $Message
    Add-Content -LiteralPath (Get-LogPath "launcher.log") -Value $line -Encoding UTF8
}

Write-Log "관리자 권한으로 실행 중입니다." "SUCCESS"

function Resolve-Executable {
    param([string]$NameOrPath)
    if ([string]::IsNullOrWhiteSpace($NameOrPath)) { return $null }
    if (Test-Path -LiteralPath $NameOrPath -PathType Leaf) {
        return (Resolve-Path -LiteralPath $NameOrPath).Path
    }
    $command = Get-Command $NameOrPath -ErrorAction SilentlyContinue
    if ($command) {
        if ($command.Source) { return $command.Source }
        if ($command.Path) { return $command.Path }
    }
    return $null
}

function Test-LocalPort {
    param([int]$Port, [int]$TimeoutMs = 350)
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $success = $async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if (-not $success) { return $false }
        $client.EndConnect($async)
        return $client.Connected
    } catch {
        return $false
    } finally {
        if ($client) { $client.Close() }
    }
}

function Get-ManagedProcessAlive {
    param([string]$Key)
    if (-not $script:Managed.ContainsKey($Key)) { return $false }
    try {
        $process = $script:Managed[$Key].Process
        $process.Refresh()
        return (-not $process.HasExited)
    } catch { return $false }
}

function Start-ManagedCommand {
    param(
        [string]$Key,
        [string]$Executable,
        [string]$Arguments,
        [string]$WorkingDirectory,
        [string]$LogName
    )

    if (Get-ManagedProcessAlive $Key) {
        Write-Log "$Key 는 이미 이 런처에서 실행 중입니다."
        return $true
    }
    if ($script:Managed.ContainsKey($Key)) { $script:Managed.Remove($Key) }

    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) {
        Write-Log "실행 파일을 찾을 수 없습니다: $Executable" "ERROR"
        return $false
    }
    if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) {
        Write-Log "작업 폴더를 찾을 수 없습니다: $WorkingDirectory" "ERROR"
        return $false
    }

    $logPath = Get-LogPath $LogName
    Add-Content -LiteralPath $logPath -Value "`r`n===== START $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') =====" -Encoding UTF8

    $commandLine = '"' + $Executable + '"'
    if (-not [string]::IsNullOrWhiteSpace($Arguments)) { $commandLine += " $Arguments" }
    $commandLine += ' >> "' + $logPath + '" 2>&1'

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.Arguments = '/d /s /c "' + $commandLine + '"'
    $psi.WorkingDirectory = $WorkingDirectory
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1"
    $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"

    try {
        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $psi
        [void]$process.Start()
        $script:Managed[$Key] = [pscustomobject]@{
            Process = $process
            Pid = $process.Id
            StartedAt = Get-Date
            LogName = $LogName
        }
        Write-Log "$Key 실행을 시작했습니다. PID=$($process.Id)" "SUCCESS"
        return $true
    } catch {
        Write-Log "$Key 실행 실패: $($_.Exception.Message)" "ERROR"
        return $false
    }
}

function Invoke-HiddenUtility {
    param([string]$Executable, [string]$Arguments)
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $Executable
    $psi.Arguments = $Arguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $psi
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $process.WaitForExit()
        return [pscustomobject]@{ ExitCode = $process.ExitCode; Stdout = $stdout.GetAwaiter().GetResult(); Stderr = $stderr.GetAwaiter().GetResult() }
    } finally { $process.Dispose() }
}

function Stop-ManagedProcess {
    param([string]$Key)
    if (-not $script:Managed.ContainsKey($Key)) {
        Write-Log "$Key 는 현재 런처의 관리 목록에 없습니다." "WARN"
        return
    }
    $entry = $script:Managed[$Key]
    $process = $entry.Process
    try {
        $process.Refresh()
        if (-not $process.HasExited) {
            $taskkill = Join-Path $env:WINDIR "System32\taskkill.exe"
            if (Test-Path $taskkill) {
                $result = Invoke-HiddenUtility $taskkill "/PID $($entry.Pid) /T /F"
                if ($result.ExitCode -ne 0) { throw "taskkill 실패: $($result.Stderr) $($result.Stdout)" }
            } else {
                $process.Kill()
            }
            Write-Log "$Key 런처 프로세스 트리를 종료했습니다. PID=$($entry.Pid)" "SUCCESS"
        } else {
            Write-Log "$Key 런처 프로세스는 이미 종료되어 있습니다."
        }
    } catch {
        Write-Log "$Key 종료 중 오류: $($_.Exception.Message)" "ERROR"
    } finally {
        try { $process.Dispose() } catch {}
        $script:Managed.Remove($Key)
    }
}

function Get-ListeningProcessIds {
    param([int]$Port)

    $ids = @()
    try {
        $connections = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop
        foreach ($connection in $connections) {
            $id = [int]$connection.OwningProcess
            if ($id -gt 0) { $ids += $id }
        }
    } catch {
        # Get-NetTCPConnection may be unavailable or blocked; use netstat as a fallback.
    }

    if ($ids.Count -eq 0) {
        $netstat = Join-Path $env:WINDIR "System32\netstat.exe"
        if (Test-Path $netstat) {
            $result = Invoke-HiddenUtility $netstat "-ano -p tcp"
            $lines = $result.Stdout -split '\r?\n'
            foreach ($line in $lines) {
                if ([string]$line -match '^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                    if ([int]$Matches[1] -eq $Port) {
                        $id = [int]$Matches[2]
                        if ($id -gt 0) { $ids += $id }
                    }
                }
            }
        }
    }

    return @($ids | Sort-Object -Unique)
}

function Test-ServiceProcessIdentity {
    param([string]$Key, $ProcessInfo)

    if (-not $ProcessInfo) { return $false }
    $commandLine = [string]$ProcessInfo.CommandLine
    $processName = [string]$ProcessInfo.Name
    $isPython = ($processName -match '(?i)^pythonw?\.exe$')

    switch ($Key) {
        "mio" {
            # Port 12394 is the dedicated development backend port. Its owner must
            # be Python running run_mio_dev.py. Do not compare the resolved EXE path:
            # Windows/venv path normalization can differ while the service is valid.
            if (-not $isPython) { return $false }
            return ($commandLine -match '(?i)run_mio_dev\.py')
        }
        "gpt" {
            # GPT-SoVITS listens on 9880; require its API script under a Python process.
            if (-not $isPython) { return $false }
            return ($commandLine -match '(?i)api_v2\.py')
        }
        "ollama" {
            return ($processName -ieq "ollama.exe" -and $commandLine -match '(?i)(^|\s)serve(\s|$)')
        }
        default { return $false }
    }
}

function Get-ProcessInfoById {
    param([int]$ProcessId)

    try {
        $info = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($info) { return $info }
    } catch {
        Write-Log "PID $ProcessId CIM 조회 실패, WMI로 재시도합니다: $($_.Exception.Message)" "WARN"
    }

    try {
        $info = Get-WmiObject -Class Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($info) { return $info }
    } catch {
        Write-Log "PID $ProcessId 프로세스 정보를 읽지 못했습니다: $($_.Exception.Message)" "WARN"
    }
    return $null
}
function Stop-ServiceProcess {
    param([ValidateSet("mio","gpt","ollama")][string]$Key)

    # Deliberately fixed allowlist: never inspect or terminate the live-use 12393 server.
    $port = switch ($Key) {
        "mio"    { 12394 }
        "gpt"    { 9880 }
        "ollama" { 11434 }
    }
    if ($Key -eq "mio" -and $port -eq 12393) {
        Write-Log "안전 차단: 실사용 서버 12393은 종료할 수 없습니다." "ERROR"
        return
    }

    $pids = @(Get-ListeningProcessIds -Port $port)
    $stoppedAny = $false
    foreach ($processId in $pids) {
        $processInfo = Get-ProcessInfoById -ProcessId $processId
        if (-not $processInfo) {
            Write-Log "$Key 포트 $port 의 PID $processId 정보를 읽지 못했습니다. 안전을 위해 종료하지 않습니다." "WARN"
            continue
        }

        if (-not (Test-ServiceProcessIdentity -Key $Key -ProcessInfo $processInfo)) {
            $name = [string]$processInfo.Name
            $commandPreview = [string]$processInfo.CommandLine
            if ($commandPreview.Length -gt 180) { $commandPreview = $commandPreview.Substring(0,180) + "..." }
            Write-Log "포트 $port 의 PID $processId ($name)를 $Key 서비스로 확인하지 못해 종료하지 않았습니다. 명령줄=$commandPreview" "WARN"
            continue
        }

        $taskkill = Join-Path $env:WINDIR "System32\taskkill.exe"
        if (-not (Test-Path $taskkill)) {
            Write-Log "taskkill.exe를 찾지 못해 PID $processId 를 종료하지 못했습니다." "ERROR"
            continue
        }
        $result = Invoke-HiddenUtility $taskkill "/PID $processId /T /F"
        $output = @($result.Stdout, $result.Stderr)
        $taskkillExitCode = $result.ExitCode
        Start-Sleep -Milliseconds 700
        $remainingPids = @(Get-ListeningProcessIds -Port $port)
        if ($remainingPids -notcontains $processId) {
            Write-Log "$Key 서비스 프로세스 종료를 확인했습니다. 포트=$port PID=$processId" "SUCCESS"
            $stoppedAny = $true
            if ($remainingPids.Count -gt 0) {
                Write-Log "대상 PID는 종료됐지만 포트 $port 를 다른 PID가 사용 중입니다: $($remainingPids -join ', ')" "WARN"
            }
        } elseif ($taskkillExitCode -eq 0) {
            Write-Log "$Key taskkill은 성공을 반환했지만 PID $processId 가 여전히 포트 $port 를 점유합니다." "ERROR"
        } else {
            Write-Log "$Key PID $processId 종료 실패 (exit=$taskkillExitCode): $($output -join ' ')" "ERROR"
        }
    }

    # If this instance also launched a wrapper process, clean it up after stopping its server child.
    if ($script:Managed.ContainsKey($Key)) {
        if ($stoppedAny -or $pids.Count -eq 0) {
            Stop-ManagedProcess $Key
            $stoppedAny = $true
        }
    }

    if (-not $stoppedAny -and $pids.Count -eq 0) {
        Write-Log "$Key 서비스는 실행 중이 아닙니다."
    }
}

function Start-Ollama {
    if (Test-LocalPort ([int]$script:Config.OllamaPort)) {
        Write-Log "Ollama API가 이미 응답합니다. 기존 인스턴스를 재사용합니다." "SUCCESS"
        return
    }
    $exe = Resolve-Executable ([string]$script:Config.OllamaExe)
    if (-not $exe) {
        Write-Log "Ollama 실행 파일을 찾지 못했습니다. 설정에서 경로를 확인하세요." "ERROR"
        return
    }
    [void](Start-ManagedCommand -Key "ollama" -Executable $exe -Arguments "serve" -WorkingDirectory (Split-Path -Parent $exe) -LogName "ollama.log")
}

function Start-GptSovits {
    if (Test-LocalPort ([int]$script:Config.GptSovitsPort)) {
        Write-Log "GPT-SoVITS API가 이미 9880 포트에서 응답합니다. 기존 인스턴스를 재사용합니다." "SUCCESS"
        return
    }

    $root = [string]$script:Config.GptSovitsRoot
    $python = Join-Path $root "runtime\python.exe"
    $api = Join-Path $root "api_v2.py"
    $config = Join-Path $root "GPT_SoVITS\configs\tts_infer.yaml"

    foreach ($required in @($python, $api, $config)) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            Write-Log "GPT-SoVITS 파일을 찾을 수 없습니다: $required" "ERROR"
            Write-Log "설정에서 GPT-SoVITS 설치 폴더를 확인하세요." "WARN"
            return
        }
    }

    $args = '"' + $api + '" -a 127.0.0.1 -p ' + [string]$script:Config.GptSovitsPort + ' -c "' + $config + '"'
    [void](Start-ManagedCommand -Key "gpt" -Executable $python -Arguments $args -WorkingDirectory $root -LogName "gpt-sovits.log")
}

function Start-Mio {
    if (Test-LocalPort ([int]$script:Config.MioPort)) {
        Write-Log "MIO 개발 서버 12394가 이미 열려 있습니다. 중복 실행하지 않습니다." "WARN"
        return
    }

    $root = [string]$script:Config.ProjectRoot
    $python = Resolve-Executable ([string]$script:Config.PythonExe)
    $backend = Join-Path $root ([string]$script:Config.MioBackendScript)

    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        Write-Log "MIO 프로젝트 폴더를 찾을 수 없습니다: $root" "ERROR"
        return
    }
    if (-not $python) {
        Write-Log "MIO Python 실행 파일을 찾을 수 없습니다: $($script:Config.PythonExe)" "ERROR"
        return
    }
    if (-not (Test-Path -LiteralPath $backend -PathType Leaf)) {
        Write-Log "MIO 백엔드 스크립트를 찾을 수 없습니다: $backend" "ERROR"
        return
    }

    $args = '-B "' + $backend + '"'
    if (-not [bool]$script:Config.AsrEnabled) {
        $args += " --no-asr"
        Write-Log "음성 입력(ASR)을 끄고 MIO를 실행합니다." "WARN"
    } else {
        Write-Log "음성 입력(ASR)을 활성화한 상태로 MIO를 실행합니다."
    }
    [void](Start-ManagedCommand -Key "mio" -Executable $python -Arguments $args -WorkingDirectory $root -LogName "mio-backend.log")
}

# The backend owns model transitions and persistence for both web and desktop clients.
Add-Type -AssemblyName System.Net.Http
$llmHandler = [System.Net.Http.HttpClientHandler]::new()
$llmHandler.UseProxy = $false
$llmHandler.AllowAutoRedirect = $false
$script:LlmHttp = [System.Net.Http.HttpClient]::new($llmHandler)
$script:LlmHttp.Timeout = [TimeSpan]::FromSeconds(4)
$script:LlmEndpoint = "http://127.0.0.1:12394/api/mio/llm-models"
$script:LlmRequest = $null
$script:LlmPosting = $false
$script:LlmState = $null
$script:LlmConnectionError = $null
$script:LlmPostError = $null
$script:LlmRefreshPending = $false
$script:LlmCatalogKey = $null

function Get-LlmLabel([string]$Id) {
    $match = $script:LlmState.models | Where-Object { $_.id -eq $Id } | Select-Object -First 1
    if ($match) { return $match.label }
    return $Id
}

function Show-LlmModelStatus {
    $picker = $script:Window.FindName("LlmModelPicker")
    $apply = $script:Window.FindName("ApplyLlmModelButton")
    $status = $script:Window.FindName("LlmModelStatus")
    $current = $script:LlmState
    $loading = $script:LlmPosting -or ($current -and $current.phase -eq "loading")
    $picker.IsEnabled = [bool]($current -and -not $current.catalogError -and -not $loading -and $picker.HasItems)
    $script:Window.FindName("LlmRefreshButton").IsEnabled = -not $loading
    $selected = if ($current) { Get-LlmLabel $current.selected } else { "확인 불가" }
    $running = "확인 불가"
    if ($current -and -not $current.runningError) {
        $running = if ($current.runningModels.Count) {
            ($current.runningModels | ForEach-Object {
                $label = Get-LlmLabel $_.id
                if ($_.contextLength) { "$label ($($_.contextLength))" } else { $label }
            }) -join ", "
        } else { "없음" }
    }
    $summary = "선택된 모델 · $selected" + [Environment]::NewLine + "Ollama 실행 중 · $running"
    $profile = $current.models | Where-Object { $_.id -eq $current.selected } | Select-Object -First 1
    if ($profile) {
        $thinking = switch ($profile.thinking) { "disabled" { "꺼짐" }; "default" { "모델 기본값" }; default { "미지원" } }
        $tools = if ($profile.tools) { "지원" } else { "미지원" }
        $images = if ($profile.vision) { "지원" } else { "미지원" }
        $context = if ($profile.configuredContextLength) { $profile.configuredContextLength } else { "Ollama 기본값" }
        $summary += [Environment]::NewLine + "Thinking $thinking · 도구 $tools · 이미지 $images · 컨텍스트 $context"
    }
    $script:Window.FindName("LlmModelSummary").Text = $summary
    $apply.IsEnabled = [bool]($picker.IsEnabled -and $picker.SelectedItem -and $picker.SelectedItem.IsEnabled -and
        ($picker.SelectedItem.Tag -ne $current.selected -or -not $current.ready))
    $status.Foreground = "#AAB1C3"
    if ($loading) {
        $label = if ($current.target) { (Get-LlmLabel $current.target) } else { "모델" }
        $status.Text = "$label 전환 중 · 진행 중인 대화가 끝나면 전환해요."
        $status.Foreground = "#CBB8FF"
    } elseif ($script:LlmConnectionError) {
        $status.Text = "$($script:LlmConnectionError) 자동으로 다시 연결해요."
        $status.Foreground = "#E3B698"
    } elseif ($script:LlmPostError) {
        $status.Text = $script:LlmPostError
        $status.Foreground = "#E3B698"
    } elseif (-not $current) {
        $status.Text = "12394 모델 API에 연결하는 중…"
    } elseif ($current.catalogError) {
        $status.Text = $current.catalogError
        $status.Foreground = "#E3B698"
    } elseif ($current.selectionMissing) {
        $status.Text = "선택된 모델이 설치된 로컬 대화 목록에 없어요. 다른 모델을 선택해 주세요."
        $status.Foreground = "#E3B698"
    } elseif ($current.runningError) {
        $status.Text = $current.runningError
        $status.Foreground = "#E3B698"
    } elseif ($current.error) {
        $status.Text = $current.error
        $status.Foreground = "#E3B698"
    } elseif ($current.resident) {
        $status.Text = "모델 로딩 완료 · 컨텍스트 $($current.contextLength)"
    } else {
        $status.Text = "선택됨 · 다음 대화에서 로드"
    }
}

function Set-LlmConnectionError([string]$Message) {
    if ($script:LlmConnectionError -ne $Message) { Write-Log $Message "WARN" }
    $script:LlmState = $null
    $script:LlmConnectionError = $Message
}

function Read-LlmModelResponse {
    $response = $null
    try {
        $response = $script:LlmRequest.GetAwaiter().GetResult()
        $code = [int]$response.StatusCode
        if (-not $response.IsSuccessStatusCode) {
            if ($code -eq 404) { return @{ Error = "12394 서버가 모델 API를 제공하지 않아요 (HTTP 404)." } }
            return @{ Error = "12394 모델 API가 HTTP $code 응답을 반환했어요." }
        }
        try {
            $payload = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json -ErrorAction Stop
        } catch {
            return @{ Error = "12394 모델 API 응답이 JSON 형식이 아니에요." }
        }
        if ($payload.schemaVersion -ne 2 -or $payload.selected -isnot [string] -or
            $payload.phase -notin @("ready","loading","error") -or $payload.ready -isnot [bool] -or
            $payload.models -isnot [array] -or $payload.runningModels -isnot [array] -or
            @($payload.models | Where-Object { $_.id -isnot [string] -or $_.label -isnot [string] -or $_.available -isnot [bool] }).Count) {
            return @{ Error = "12394 모델 API 응답 형식이 이 실행기와 호환되지 않아요." }
        }
        return @{ State = $payload }
    } catch {
        $exception = $_.Exception.GetBaseException()
        if ($exception -is [System.OperationCanceledException]) {
            return @{ Error = "12394 모델 API 응답 시간이 초과됐어요." }
        }
        if ($exception -is [System.Net.Sockets.SocketException] -and
            $exception.SocketErrorCode -eq [System.Net.Sockets.SocketError]::ConnectionRefused) {
            return @{ Error = "12394 개발 서버가 연결을 거부했어요." }
        }
        return @{ Error = "12394 모델 API에 연결하지 못했어요 ($($exception.Message))." }
    } finally {
        if ($response) { $response.Dispose() }
    }
}

function Update-LlmModelStatus {
    param([switch]$Refresh)
    if ($Refresh) { $script:LlmRefreshPending = $true }
    if ($script:LlmRequest -and -not $script:LlmRequest.IsCompleted) { return }
    if ($script:LlmRequest) {
        $reply = Read-LlmModelResponse
        $wasPosting = $script:LlmPosting
        $script:LlmPosting = $false
        $script:LlmRequest = $null
        if ($reply.Error) {
            if ($wasPosting) { $script:LlmPostError = "모델 전환 요청을 확인하지 못했어요." }
            Set-LlmConnectionError $reply.Error
        } else {
            $before = $script:LlmState
            if ($script:LlmConnectionError) { Write-Log "12394 모델 API에 다시 연결했습니다." }
            $script:LlmState = $reply.State
            $script:LlmConnectionError = $null
            if ($wasPosting -or $script:LlmState.phase -eq "loading" -or
                ($before -and $before.selected -ne $script:LlmState.selected)) {
                $script:LlmPostError = $null
            }
            $picker = $script:Window.FindName("LlmModelPicker")
            $sync = -not $before -or $wasPosting -or $before.phase -ne $script:LlmState.phase -or $before.selected -ne $script:LlmState.selected
            $value = if ($sync -or -not $picker.SelectedItem) { $script:LlmState.selected } else { $picker.SelectedItem.Tag }
            $catalogKey = ConvertTo-Json -InputObject $script:LlmState.models -Depth 4 -Compress
            if ($script:LlmCatalogKey -ne $catalogKey) {
                $picker.Items.Clear()
                foreach ($model in $script:LlmState.models) {
                    $item = [System.Windows.Controls.ComboBoxItem]::new()
                    $item.Tag = $model.id
                    $item.Content = $model.label + $(if (-not $model.available) { " (개발용 8192 태그 필요)" })
                    $item.IsEnabled = [bool]$model.available
                    [void]$picker.Items.Add($item)
                }
                $script:LlmCatalogKey = $catalogKey
            }
            $match = $picker.Items | Where-Object Tag -eq $value | Select-Object -First 1
            if (-not $match) {
                $match = $picker.Items | Where-Object Tag -eq $script:LlmState.selected | Select-Object -First 1
            }
            $picker.SelectedItem = $match
        }
        Show-LlmModelStatus
    }
    $url = $script:LlmEndpoint
    if ($script:LlmRefreshPending) { $url += "?refresh=true"; $script:LlmRefreshPending = $false }
    $script:LlmRequest = $script:LlmHttp.GetAsync($url)
}

function Set-LlmModelFromPicker {
    $picker = $script:Window.FindName("LlmModelPicker")
    if (-not $script:Window.FindName("ApplyLlmModelButton").IsEnabled -or $script:LlmPosting) { return }
    $script:LlmPostError = $null
    $script:LlmPosting = $true
    $json = @{ model = [string]$picker.SelectedItem.Tag } | ConvertTo-Json -Compress
    $body = [System.Net.Http.StringContent]::new($json, [Text.Encoding]::UTF8, "application/json")
    try {
        $script:LlmRequest = $script:LlmHttp.PostAsync($script:LlmEndpoint, $body)
    } catch {
        $body.Dispose()
        $script:LlmPosting = $false
        Set-LlmConnectionError "12394 모델 전환 요청을 시작하지 못했어요."
    }
    Show-LlmModelStatus
}

function Start-OlvDesktopApp {
    $path = [string]$script:Config.OlvDesktopAppPath
    if ([string]::IsNullOrWhiteSpace($path)) {
        Write-Log "OLV Desktop App 경로가 아직 설정되지 않았습니다. 설정에서 Open-LLM-VTuber 데스크톱 앱 실행 파일을 선택하세요." "WARN"
        Set-Page "Settings"
        [System.Windows.MessageBox]::Show(
            "OLV Desktop App 실행 파일을 아직 지정하지 않았어요.`n설정 화면의 'OLV Desktop App 실행 파일'에서 .exe 또는 바로가기를 한 번 선택해 주세요.",
            "OLV Desktop App 경로 설정",
            [System.Windows.MessageBoxButton]::OK,
            [System.Windows.MessageBoxImage]::Information
        ) | Out-Null
        return
    }
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Write-Log "OLV Desktop App을 찾을 수 없습니다: $path" "ERROR"
        Set-Page "Settings"
        return
    }

    $working = Split-Path -Parent $path
    $args = [string]$script:Config.OlvDesktopAppArgs
    try {
        $extension = [IO.Path]::GetExtension($path).ToLowerInvariant()
        if ($extension -in @(".bat", ".cmd")) {
            $quoted = '"' + $path + '"'
            if (-not [string]::IsNullOrWhiteSpace($args)) { $quoted += " $args" }
            Start-Process -FilePath $env:ComSpec -ArgumentList ('/d /s /c "' + $quoted + '"') -WorkingDirectory $working -WindowStyle Hidden | Out-Null
        } elseif ($extension -eq ".ps1") {
            $ps = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
            $launchArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $path + '"'
            if (-not [string]::IsNullOrWhiteSpace($args)) { $launchArgs += " $args" }
            Start-Process -FilePath $ps -ArgumentList $launchArgs -WorkingDirectory $working -WindowStyle Hidden | Out-Null
        } else {
            # PowerShell 5.1 rejects an empty -ArgumentList. Omit it when no arguments are configured.
            if ([string]::IsNullOrWhiteSpace($args)) {
                Start-Process -FilePath $path -WorkingDirectory $working | Out-Null
            } else {
                Start-Process -FilePath $path -ArgumentList $args -WorkingDirectory $working | Out-Null
            }
        }
        Write-Log "OLV Desktop App 실행을 요청했습니다: $path" "SUCCESS"
    } catch {
        Write-Log "OLV Desktop App 실행 실패: $($_.Exception.Message)" "ERROR"
    }
}

function Resolve-OlvExecutable {
    $path = [string]$script:Config.OlvDesktopAppPath
    if ([string]::IsNullOrWhiteSpace($path)) { throw "설정에서 OLV Desktop App 실행 파일을 지정해 주세요." }
    $path = [Environment]::ExpandEnvironmentVariables($path.Trim())
    if ([IO.Path]::GetExtension($path) -ieq ".lnk") {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $null
        try {
            $shortcut = $shell.CreateShortcut($path)
            $path = [Environment]::ExpandEnvironmentVariables([string]$shortcut.TargetPath)
        } finally {
            if ($shortcut) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shortcut) }
            [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
        }
    }
    if ([string]::IsNullOrWhiteSpace($path) -or [IO.Path]::GetExtension($path) -ine ".exe" -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "완전 종료하려면 설정에서 OLV 앱의 실제 .exe 또는 해당 .exe 바로가기를 지정해 주세요."
    }
    $resolved = (Get-Item -LiteralPath $path -ErrorAction Stop).FullName
    # Never terminate generic hosts, browsers, or the control center itself.
    $blocked = @('python.exe','pythonw.exe','node.exe','electron.exe','cmd.exe','powershell.exe','pwsh.exe','wscript.exe','cscript.exe','explorer.exe','chrome.exe','msedge.exe','firefox.exe','ollama.exe','mio-control-center.exe','update.exe','rundll32.exe','conhost.exe','svchost.exe','services.exe','winlogon.exe','system.exe','taskmgr.exe')
    if ($blocked -contains [IO.Path]::GetFileName($resolved).ToLowerInvariant()) {
        throw "공용 실행 파일이나 업데이트 실행기는 종료하지 않습니다. OLV 전용 .exe를 선택해 주세요."
    }
    return $resolved
}

function Get-OlvAppProcesses {
    param([string]$Executable)
    $name = [IO.Path]::GetFileName($Executable).Replace("'", "''")
    # All Electron processes with the same exact executable, including tray-only instances.
    @(Get-CimInstance -ClassName Win32_Process -Filter "Name = '$name'" -ErrorAction Stop | Where-Object {
        $_.ExecutablePath -and ([string]$_.ExecutablePath -ieq $Executable)
    })
}

function Stop-OlvDesktopApp {
    try {
        $exe = Resolve-OlvExecutable
        $matches = @(Get-OlvAppProcesses -Executable $exe)
        if ($matches.Count -eq 0) {
            Write-Log "OLV Desktop App: 일치하는 실행 중 프로세스가 없습니다."
            return
        }
        # Stop main processes first, then remaining renderer/GPU processes. Do not kill
        # an unrelated child tree (e.g. a browser or Python backend launched by the app).
        $ordered = @($matches | Sort-Object @{Expression={ if ([string]$_.CommandLine -match '(?i)(^|\s)--type=') { 1 } else { 0 } }})
        foreach ($entry in $ordered) {
            $processId = [int]$entry.ProcessId
            try {
                $current = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $processId" -ErrorAction Stop
                if (-not $current -or [string]$current.ExecutablePath -ine $exe -or $current.CreationDate -ne $entry.CreationDate) { continue }
                Stop-Process -Id $processId -Force -ErrorAction Stop
            } catch {
                if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
                    Write-Log "OLV PID $processId 종료 실패: $($_.Exception.Message)" "WARN"
                }
            }
        }
        $remaining = @(Get-OlvAppProcesses -Executable $exe)
        if ($remaining.Count -eq 0) {
            Write-Log "OLV Desktop App 완전 종료. MIO 백엔드 및 다른 서비스는 유지합니다." "SUCCESS"
        } else {
            Write-Log "OLV 종료 요청 후 남은 프로세스: $($remaining.ProcessId -join ', '). 다시 종료를 시도해 주세요." "WARN"
        }
    } catch {
        Write-Log "OLV Desktop App 종료 실패: $($_.Exception.Message)" "WARN"
        [void][System.Windows.MessageBox]::Show($_.Exception.Message, "OLV Desktop App 종료")
    }
}

function Copy-LogPane {
    param([string]$ControlName, [string]$DisplayName)
    $box = $script:Window.FindName($ControlName)
    if (-not $box -or [string]::IsNullOrWhiteSpace([string]$box.Text)) { return }
    try {
        [System.Windows.Clipboard]::SetDataObject([string]$box.Text, $true)
        Write-Log "$DisplayName 표시 로그를 클립보드에 복사했습니다." "SUCCESS"
    } catch {
        Write-Log "$DisplayName 로그 복사 실패: $($_.Exception.Message)" "WARN"
    }
}

function Start-WebBuild {
    if (Get-ManagedProcessAlive "build") {
        Write-Log "웹 UI 빌드가 이미 진행 중입니다." "WARN"
        return
    }
    $root = [string]$script:Config.ProjectRoot
    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        Write-Log "프로젝트 폴더를 찾을 수 없습니다: $root" "ERROR"
        return
    }
    $npm = Resolve-Executable "npm.cmd"
    if (-not $npm) { $npm = Resolve-Executable "npm" }
    if (-not $npm) {
        Write-Log "npm을 찾지 못했습니다. Node.js 설치 및 PATH를 확인하세요." "ERROR"
        return
    }
    [void](Start-ManagedCommand -Key "build" -Executable $npm -Arguments "run build:web" -WorkingDirectory $root -LogName "web-build.log")
    Write-Log "웹 UI 빌드를 시작했습니다."
}

function Start-All {
    Write-Log "전체 실행 요청을 받았습니다."
    Start-Ollama
    Start-GptSovits
    $script:PendingMioStartAt = (Get-Date).AddSeconds(12)
    Write-Log "GPT-SoVITS 초기화를 위해 12초 뒤 MIO 백엔드를 실행합니다."
}

function Stop-All {
    $script:PendingMioStartAt = $null
    Write-Log "전체 종료 요청: 포트와 실행 파일이 일치하는 미오 개발 서버, GPT-SoVITS, Ollama를 종료합니다. 12393은 보호됩니다."
    Stop-ManagedProcess "build"
    Stop-ServiceProcess "mio"
    Stop-ServiceProcess "gpt"
    Stop-ServiceProcess "ollama"
    Write-Log "대상 서비스 종료 요청을 마쳤습니다." "SUCCESS"
}

function Set-StatusText {
    param([string]$Name, [string]$Text, [string]$Color)
    $control = $script:Window.FindName($Name)
    if ($control) {
        $control.Text = $Text
        $control.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString($Color)
    }
}

function Update-ServiceStatus {
    $services = @(
        @{ Key="ollama"; Port=[int]$script:Config.OllamaPort; Card="OllamaCardStatus"; Detail="OllamaServiceStatus" },
        @{ Key="gpt"; Port=[int]$script:Config.GptSovitsPort; Card="TtsCardStatus"; Detail="TtsServiceStatus" },
        @{ Key="mio"; Port=[int]$script:Config.MioPort; Card="MioCardStatus"; Detail="MioServiceStatus" }
    )

    $up = @{}
    foreach ($service in $services) {
        $isUp = Test-LocalPort $service.Port
        $up[$service.Key] = $isUp
        if ($isUp) {
            $label = "실행 중"
            $color = "#78D9AA"
        } elseif (Get-ManagedProcessAlive $service.Key) {
            $label = "시작 중"
            $color = "#F0C879"
        } else {
            $label = "중지됨"
            $color = "#A1A9BB"
        }
        Set-StatusText $service.Card $label $color
        Set-StatusText $service.Detail $label $color
    }

    if ($up["mio"]) {
        Set-StatusText "OverallStatus" "미오 접속 가능" "#78D9AA"
    } elseif ($up["ollama"] -or $up["gpt"]) {
        Set-StatusText "OverallStatus" "일부 서비스 실행 중" "#F0C879"
    } else {
        Set-StatusText "OverallStatus" "대기 중" "#A1A9BB"
    }

    if ($script:PendingMioStartAt -and (Get-Date) -ge $script:PendingMioStartAt) {
        $script:PendingMioStartAt = $null
        Start-Mio
    }

    if ($script:Managed.ContainsKey("build") -and -not (Get-ManagedProcessAlive "build")) {
        try {
            $exitCode = $script:Managed["build"].Process.ExitCode
            if ($exitCode -eq 0) {
                Write-Log "웹 UI 빌드가 성공적으로 끝났습니다." "SUCCESS"
            } else {
                Write-Log "웹 UI 빌드가 종료 코드 $exitCode 로 끝났습니다. web-build.log를 확인하세요." "ERROR"
            }
        } catch {}
        try { $script:Managed["build"].Process.Dispose() } catch {}
        $script:Managed.Remove("build")
    }
}

function Add-LogBufferLines {
    param([string]$FileName, [string[]]$Lines)

    if (-not $script:LogBuffers.ContainsKey($FileName)) {
        $script:LogBuffers[$FileName] = New-Object 'System.Collections.Generic.List[string]'
    }
    foreach ($line in $Lines) {
        if ($null -ne $line -and $line -ne "") {
            $script:LogBuffers[$FileName].Add([string]$line)
        }
    }
    while ($script:LogBuffers[$FileName].Count -gt 45) {
        $script:LogBuffers[$FileName].RemoveAt(0)
    }
}

function Read-LogDelta {
    param([string]$FileName, [string]$Path)

    if (-not $script:LogBuffers.ContainsKey($FileName)) {
        $script:LogBuffers[$FileName] = New-Object 'System.Collections.Generic.List[string]'
        $script:LogCarry[$FileName] = ""
        if (Test-Path -LiteralPath $Path) {
            $initialLines = @(Get-Content -LiteralPath $Path -Tail 45 -ErrorAction Stop)
            Add-LogBufferLines -FileName $FileName -Lines $initialLines
            $script:LogOffsets[$FileName] = (Get-Item -LiteralPath $Path).Length
        } else {
            $script:LogOffsets[$FileName] = 0
        }
    }

    if (-not (Test-Path -LiteralPath $Path)) { return }
    $fileLength = (Get-Item -LiteralPath $Path).Length
    if (-not $script:LogOffsets.ContainsKey($FileName)) { $script:LogOffsets[$FileName] = 0 }

    if ($fileLength -lt [long]$script:LogOffsets[$FileName]) {
        $script:LogBuffers[$FileName].Clear()
        $script:LogCarry[$FileName] = ""
        $script:LogOffsets[$FileName] = 0
    }

    if ($fileLength -le [long]$script:LogOffsets[$FileName]) { return }

    $stream = $null
    $reader = $null
    try {
        $stream = [System.IO.File]::Open(
            $Path,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::Read,
            [System.IO.FileShare]::ReadWrite
        )
        [void]$stream.Seek([long]$script:LogOffsets[$FileName], [System.IO.SeekOrigin]::Begin)
        $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8, $true)
        $chunk = $reader.ReadToEnd()
        $script:LogOffsets[$FileName] = $stream.Position

        if (-not [string]::IsNullOrEmpty($chunk)) {
            $combined = [string]$script:LogCarry[$FileName] + $chunk
            $parts = [regex]::Split($combined, "\r\n|\n|\r")
            $endsWithNewline = $combined.EndsWith("`n") -or $combined.EndsWith("`r")
            $lastIndex = $parts.Length - 1
            for ($i = 0; $i -lt $lastIndex; $i++) {
                Add-LogBufferLines -FileName $FileName -Lines @($parts[$i])
            }
            if ($endsWithNewline) {
                $script:LogCarry[$FileName] = ""
            } else {
                $script:LogCarry[$FileName] = [string]$parts[$lastIndex]
            }
        }
    } finally {
        if ($reader) { $reader.Dispose() }
        elseif ($stream) { $stream.Dispose() }
    }
}

function Refresh-LogView {
    if (-not $script:Window) { return }

    $panes = @(
        @{ File = "mio-backend.log"; Control = "MioLogText" },
        @{ File = "gpt-sovits.log"; Control = "GptLogText" },
        @{ File = "ollama.log"; Control = "OllamaLogText" },
        @{ File = "web-build.log"; Control = "BuildLogText" },
        @{ File = "launcher.log"; Control = "LauncherLogText" }
    )

    foreach ($pane in $panes) {
        $box = $script:Window.FindName($pane.Control)
        if (-not $box) { continue }
        $path = Get-LogPath $pane.File
        if (Test-Path -LiteralPath $path) {
            try {
                $wasAtBottom = $true
                $oldOffset = 0.0
                try {
                    $oldOffset = [double]$box.VerticalOffset
                    $wasAtBottom = (($box.VerticalOffset + $box.ViewportHeight) -ge ($box.ExtentHeight - 3))
                } catch {}

                Read-LogDelta -FileName $pane.File -Path $path
                $lines = @($script:LogBuffers[$pane.File].ToArray())
                $carry = [string]$script:LogCarry[$pane.File]
                if (-not [string]::IsNullOrEmpty($carry)) { $lines += $carry }
                if ($lines.Count -eq 0) { $box.Text = "로그 대기 중..." }
                else { $box.Text = ($lines -join [Environment]::NewLine) }

                if ($wasAtBottom) {
                    $box.ScrollToEnd()
                } else {
                    $box.ScrollToVerticalOffset($oldOffset)
                }
            } catch {
                $box.Text = "로그 읽기 오류: $($_.Exception.Message)"
            }
        } else {
            $box.Text = "아직 로그가 없습니다."
        }
    }
}

function Clear-AllLogPanes {
    $answer = [System.Windows.MessageBox]::Show(
        "5개 로그 패널의 표시 내용을 모두 초기화할까요?`n실행 중인 프로세스의 로그 파일은 보존하고, 지금 이후에 기록되는 내용부터 다시 표시합니다.",
        "전체 로그 초기화",
        [System.Windows.MessageBoxButton]::YesNo,
        [System.Windows.MessageBoxImage]::Question
    )
    if ($answer -ne [System.Windows.MessageBoxResult]::Yes) { return }

    $panes = @(
        @{ File = "mio-backend.log"; Control = "MioLogText" },
        @{ File = "gpt-sovits.log"; Control = "GptLogText" },
        @{ File = "ollama.log"; Control = "OllamaLogText" },
        @{ File = "web-build.log"; Control = "BuildLogText" },
        @{ File = "launcher.log"; Control = "LauncherLogText" }
    )

    foreach ($pane in $panes) {
        $path = Get-LogPath $pane.File
        if (Test-Path -LiteralPath $path) {
            $script:LogOffsets[$pane.File] = (Get-Item -LiteralPath $path).Length
        } else {
            $script:LogOffsets[$pane.File] = 0
        }

        $script:LogBuffers[$pane.File] = New-Object 'System.Collections.Generic.List[string]'
        $script:LogCarry[$pane.File] = ""

        $box = $script:Window.FindName($pane.Control)
        if ($box) {
            $box.Clear()
            $box.Text = "전체 로그 초기화됨. 새 기록 대기 중..."
        }
    }
}

function Clear-LogPane {
    param(
        [string]$FileName,
        [string]$ControlName,
        [string]$DisplayName
    )

    $answer = [System.Windows.MessageBox]::Show(
        "$DisplayName 로그 표시 내용을 초기화할까요?`n실행 중인 프로세스의 로그 파일은 보존하고, 지금 이후에 기록되는 내용부터 다시 표시합니다.",
        "$DisplayName 로그 초기화",
        [System.Windows.MessageBoxButton]::YesNo,
        [System.Windows.MessageBoxImage]::Question
    )
    if ($answer -ne [System.Windows.MessageBoxResult]::Yes) { return }

    $path = Get-LogPath $FileName
    if (Test-Path -LiteralPath $path) {
        $script:LogOffsets[$FileName] = (Get-Item -LiteralPath $path).Length
    } else {
        $script:LogOffsets[$FileName] = 0
    }
    $script:LogBuffers[$FileName] = New-Object 'System.Collections.Generic.List[string]'
    $script:LogCarry[$FileName] = ""

    $box = $script:Window.FindName($ControlName)
    if ($box) { $box.Text = "로그 초기화됨. 새 기록 대기 중..." }

    Write-Log "$DisplayName 로그 화면을 초기화했습니다."
    Refresh-LogView
}
function Set-Page {
    param([string]$Page)
    $script:CurrentPage = $Page
    if ($Page -eq "Settings") { Update-LlmModelStatus -Refresh }
    foreach ($name in @("DashboardPage","ServicesPage","SettingsPage")) {
        $script:Window.FindName($name).Visibility = "Collapsed"
    }
    $script:Window.FindName($Page + "Page").Visibility = "Visible"

    $titles = @{
        Dashboard = @("대시보드", "미오를 실행하고 현재 상태를 한눈에 확인해.")
        Services  = @("서비스 관리", "서비스별 상태와 실행을 개별적으로 제어해.")
        Settings  = @("설정", "프로그램 경로와 음성 입력, OLV 앱 실행 파일을 지정해.")
    }
    $script:Window.FindName("PageTitle").Text = $titles[$Page][0]
    $script:Window.FindName("PageSubtitle").Text = $titles[$Page][1]

    $navItems = @(
        @{ Name="DashboardNav"; Page="Dashboard" },
        @{ Name="ServicesNav"; Page="Services" },
        @{ Name="SettingsNav"; Page="Settings" }
    )
    foreach ($item in $navItems) {
        $button = $script:Window.FindName($item.Name)
        if ($item.Page -eq $Page) { $button.Background = "#3A2C58" }
        else { $button.Background = "Transparent" }
    }

    if ($Page -eq "Settings") { Load-SettingsIntoUi }
}

function Load-SettingsIntoUi {
    $script:Window.FindName("ProjectRootBox").Text = [string]$script:Config.ProjectRoot
    $script:Window.FindName("PythonExeBox").Text = [string]$script:Config.PythonExe
    $script:Window.FindName("GptRootBox").Text = [string]$script:Config.GptSovitsRoot
    $script:Window.FindName("OlvAppPathBox").Text = [string]$script:Config.OlvDesktopAppPath
    $script:Window.FindName("OlvAppArgsBox").Text = [string]$script:Config.OlvDesktopAppArgs
    $script:Window.FindName("AsrEnabledCheck").IsChecked = [bool]$script:Config.AsrEnabled
    $script:Window.FindName("OllamaExeBox").Text = [string]$script:Config.OllamaExe
    $script:Window.FindName("CloseToTrayCheck").IsChecked = [bool]$script:Config.CloseToTray
}

function Save-Settings {
    $script:Config.ProjectRoot = $script:Window.FindName("ProjectRootBox").Text.Trim()
    $script:Config.PythonExe = $script:Window.FindName("PythonExeBox").Text.Trim()
    $script:Config.GptSovitsRoot = $script:Window.FindName("GptRootBox").Text.Trim()
    $script:Config.OlvDesktopAppPath = $script:Window.FindName("OlvAppPathBox").Text.Trim()
    $script:Config.OlvDesktopAppArgs = $script:Window.FindName("OlvAppArgsBox").Text.Trim()
    $script:Config.AsrEnabled = [bool]$script:Window.FindName("AsrEnabledCheck").IsChecked
    $script:Config.OllamaExe = $script:Window.FindName("OllamaExeBox").Text.Trim()
    $script:Config.CloseToTray = [bool]$script:Window.FindName("CloseToTrayCheck").IsChecked

    $script:Config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $script:ConfigPath -Encoding UTF8
    if ($script:NotifyIcon) {
        $script:NotifyIcon.Visible = $true
    }
    $script:Window.FindName("AsrSummary").Text = if ([bool]$script:Config.AsrEnabled) { "음성 입력: 활성화" } else { "음성 입력: 비활성화" }
    if ([bool]$script:Config.CloseToTray) {
        Write-Log "트레이 아이콘은 항상 표시됩니다. X 버튼은 트레이 최소화로 설정됐습니다." "SUCCESS"
    } else {
        Write-Log "트레이 아이콘은 계속 표시됩니다. X 버튼을 누르면 Control Center를 완전히 종료하도록 설정됐습니다."
    }
    Write-Log "설정을 저장했습니다." "SUCCESS"
    [System.Windows.MessageBox]::Show(
        "설정을 저장했습니다.",
        "MIO Control Center",
        [System.Windows.MessageBoxButton]::OK,
        [System.Windows.MessageBoxImage]::Information
    ) | Out-Null
}

function Restore-ControlCenterFromTray {
    if ($script:Window) {
        $script:Window.Show()
        if ($script:Window.WindowState -eq [System.Windows.WindowState]::Minimized) {
            $script:Window.WindowState = [System.Windows.WindowState]::Normal
        }
        $script:Window.Activate() | Out-Null
        Update-LlmModelStatus -Refresh
    }
    # The tray icon stays visible for the entire lifetime of the Control Center.
    if ($script:NotifyIcon) {
        $script:NotifyIcon.Visible = $true
    }
}

function Exit-ControlCenter {
    $script:AllowExit = $true
    if ($script:NotifyIcon) {
        $script:NotifyIcon.Visible = $false
        $script:NotifyIcon.Dispose()
        $script:NotifyIcon = $null
    }
    if ($script:Window) { $script:Window.Close() }
}

function Initialize-TrayIcon {
    $script:NotifyIcon = New-Object System.Windows.Forms.NotifyIcon
    $iconPath = Join-Path $script:Root "MIO.ico"
    if (Test-Path -LiteralPath $iconPath) {
        $script:TrayIconImage = [System.Drawing.Icon]::new($iconPath)
        $script:NotifyIcon.Icon = $script:TrayIconImage
    } else {
        $script:NotifyIcon.Icon = [System.Drawing.SystemIcons]::Application
    }
    $script:NotifyIcon.Text = "MIO Control Center"
    # Always show the icon while the Control Center is running. The setting controls
    # only what the window X button does (exit vs. hide to tray).
    $menu = [System.Windows.Forms.ContextMenuStrip]::new()
    $openItem = [System.Windows.Forms.ToolStripMenuItem]::new("MIO Control Center 열기")
    $exitItem = [System.Windows.Forms.ToolStripMenuItem]::new("완전히 종료")
    [void]$menu.Items.Add($openItem)
    [void]$menu.Items.Add([System.Windows.Forms.ToolStripSeparator]::new())
    [void]$menu.Items.Add($exitItem)

    $openItem.Add_Click({ Restore-ControlCenterFromTray })
    $exitItem.Add_Click({ Exit-ControlCenter })
    $script:NotifyIcon.ContextMenuStrip = $menu
    $script:NotifyIcon.Add_DoubleClick({ Restore-ControlCenterFromTray })
    $script:NotifyIcon.Visible = $true
}

function Hide-ControlCenterToTray {
    if (-not $script:NotifyIcon) { return }
    $script:NotifyIcon.Visible = $true
    $script:Window.Hide()
    Write-Log "Control Center 창을 숨겼습니다. 트레이에서 복원할 수 있습니다."
}

function Browse-FolderInto {
    param([string]$TargetName)
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.ShowNewFolderButton = $false
    $current = [string]$script:Window.FindName($TargetName).Text
    if (Test-Path $current -PathType Container) { $dialog.SelectedPath = $current }
    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        $script:Window.FindName($TargetName).Text = $dialog.SelectedPath
    }
}

function Browse-FileInto {
    param([string]$TargetName, [string]$Filter)
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.CheckFileExists = $true
    $dialog.Multiselect = $false
    $dialog.Filter = $Filter
    $current = [string]$script:Window.FindName($TargetName).Text
    if (Test-Path $current -PathType Leaf) {
        $dialog.InitialDirectory = Split-Path -Parent $current
        $dialog.FileName = Split-Path -Leaf $current
    }
    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        $script:Window.FindName($TargetName).Text = $dialog.FileName
    }
}

[xml]$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="MIO Control Center 1.5.2" Height="900" Width="1500"
        MinHeight="760" MinWidth="1280"
        WindowStartupLocation="CenterScreen"
        Background="#0B0D14" Foreground="#F4F2FA"
        FontFamily="Segoe UI" ResizeMode="CanResize">
    <Window.Resources>
        <Style TargetType="{x:Type Button}">
            <Setter Property="Foreground" Value="#F7F4FF"/>
            <Setter Property="Background" Value="#292E40"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Padding" Value="13,10"/>
            <Setter Property="FontSize" Value="12"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type Button}">
                        <Border x:Name="ButtonBorder" Background="{TemplateBinding Background}" CornerRadius="9" Padding="{TemplateBinding Padding}">
                            <ContentPresenter HorizontalAlignment="{TemplateBinding HorizontalContentAlignment}" VerticalAlignment="{TemplateBinding VerticalContentAlignment}"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="ButtonBorder" Property="Opacity" Value="0.84"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter TargetName="ButtonBorder" Property="Opacity" Value="0.38"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        <Style TargetType="{x:Type TextBox}">
            <Setter Property="Foreground" Value="#F4F2FA"/>
            <Setter Property="Background" Value="#171A25"/>
            <Setter Property="BorderBrush" Value="#303548"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="10,8"/>
            <Setter Property="FontSize" Value="12"/>
            <Setter Property="CaretBrush" Value="#C5AEFF"/>
        </Style>
        <Style TargetType="{x:Type CheckBox}">
            <Setter Property="Foreground" Value="#E9E5F2"/>
            <Setter Property="FontSize" Value="12"/>
            <Setter Property="Margin" Value="0,6,0,6"/>
        </Style>
        <Style TargetType="{x:Type ComboBox}">
            <Setter Property="Foreground" Value="#F4F2FA"/>
            <Setter Property="Background" Value="#171A25"/>
            <Setter Property="Padding" Value="8,6"/>
        </Style>

        <Style x:Key="LlmModelItemStyle" TargetType="{x:Type ComboBoxItem}">
            <Setter Property="Foreground" Value="#F4F2FA"/>
            <Setter Property="Background" Value="#171A25"/>
            <Setter Property="Padding" Value="10,6"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ComboBoxItem}">
                        <Border x:Name="Item" Background="{TemplateBinding Background}" Padding="{TemplateBinding Padding}">
                            <ContentPresenter/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsHighlighted" Value="True">
                                <Setter TargetName="Item" Property="Background" Value="#30364B"/>
                            </Trigger>
                            <Trigger Property="IsSelected" Value="True">
                                <Setter TargetName="Item" Property="Background" Value="#473562"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter Property="Foreground" Value="#939AAF"/>
                                <Setter TargetName="Item" Property="Background" Value="#1C202C"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        <Style x:Key="LlmModelPickerStyle" TargetType="{x:Type ComboBox}" BasedOn="{StaticResource {x:Type ComboBox}}">
            <Setter Property="BorderBrush" Value="#40465B"/>
            <Setter Property="ItemContainerStyle" Value="{StaticResource LlmModelItemStyle}"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ComboBox}">
                        <Grid>
                            <ToggleButton x:Name="Toggle" Focusable="False" ClickMode="Press"
                                          IsChecked="{Binding IsDropDownOpen, RelativeSource={RelativeSource TemplatedParent}, Mode=TwoWay}">
                                <ToggleButton.Template>
                                    <ControlTemplate TargetType="{x:Type ToggleButton}">
                                        <Border x:Name="Face" Background="#171A25" BorderBrush="#40465B" BorderThickness="1" CornerRadius="5">
                                            <Path HorizontalAlignment="Right" VerticalAlignment="Center" Margin="0,0,11,0"
                                                  Data="M 0 0 L 4 4 L 8 0" Stroke="#CBB8FF" StrokeThickness="1.5"/>
                                        </Border>
                                        <ControlTemplate.Triggers>
                                            <Trigger Property="IsMouseOver" Value="True">
                                                <Setter TargetName="Face" Property="Background" Value="#262B3D"/>
                                            </Trigger>
                                            <Trigger Property="IsChecked" Value="True">
                                                <Setter TargetName="Face" Property="BorderBrush" Value="#A993DD"/>
                                            </Trigger>
                                            <Trigger Property="IsEnabled" Value="False">
                                                <Setter TargetName="Face" Property="Background" Value="#202431"/>
                                            </Trigger>
                                        </ControlTemplate.Triggers>
                                    </ControlTemplate>
                                </ToggleButton.Template>
                            </ToggleButton>
                            <ContentPresenter Content="{TemplateBinding SelectionBoxItem}"
                                              ContentTemplate="{TemplateBinding SelectionBoxItemTemplate}"
                                              Margin="10,2,28,2" VerticalAlignment="Center" IsHitTestVisible="False"/>
                            <Popup x:Name="PART_Popup" Placement="Bottom" AllowsTransparency="True" Focusable="False"
                                   IsOpen="{TemplateBinding IsDropDownOpen}">
                                <Border Background="#171A25" BorderBrush="#483E60" BorderThickness="1" CornerRadius="4"
                                        MinWidth="{Binding ActualWidth, RelativeSource={RelativeSource TemplatedParent}}">
                                    <ScrollViewer MaxHeight="{TemplateBinding MaxDropDownHeight}">
                                        <ItemsPresenter KeyboardNavigation.DirectionalNavigation="Contained"/>
                                    </ScrollViewer>
                                </Border>
                            </Popup>
                        </Grid>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsKeyboardFocusWithin" Value="True">
                                <Setter TargetName="Toggle" Property="Opacity" Value="0.90"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter Property="Foreground" Value="#A4AAC0"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
    </Window.Resources>

    <Grid>
        <Grid.ColumnDefinitions>
            <ColumnDefinition Width="208"/>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="450"/>
        </Grid.ColumnDefinitions>
        <Grid.RowDefinitions>
            <RowDefinition Height="86"/>
            <RowDefinition Height="*"/>
        </Grid.RowDefinitions>

        <!-- LEFT NAVIGATION -->
        <Border Grid.Column="0" Grid.RowSpan="2" Background="#11141E" BorderBrush="#242838" BorderThickness="0,0,1,0">
            <Grid Margin="16,22,16,16">
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>
                <StackPanel Grid.Row="0" Orientation="Horizontal" Margin="2,0,0,26">
                    <Border Width="42" Height="42" CornerRadius="13" Background="#34294D">
                        <TextBlock Text="M" Foreground="#E5D5FF" FontSize="25" FontWeight="Bold" HorizontalAlignment="Center" VerticalAlignment="Center"/>
                    </Border>
                    <StackPanel Margin="10,2,0,0" VerticalAlignment="Center">
                        <TextBlock Text="MIO CONTROL" FontSize="13" FontWeight="Bold" Foreground="#F7F3FF"/>
                        <TextBlock Text="LOCAL AI COMPANION" FontSize="8" Foreground="#A99ABD" Margin="0,3,0,0"/>
                    </StackPanel>
                </StackPanel>
                <StackPanel Grid.Row="1">
                    <TextBlock Text="WORKSPACE" FontSize="9" Foreground="#747D93" Margin="9,0,0,11"/>
                    <Button x:Name="DashboardNav" Content="⌂   대시보드" HorizontalContentAlignment="Left" Background="#3A2C58" Margin="0,0,0,7"/>
                    <Button x:Name="ServicesNav" Content="▦   서비스 관리" HorizontalContentAlignment="Left" Background="Transparent" Margin="0,0,0,7"/>
                    <Button x:Name="SettingsNav" Content="⚙   설정" HorizontalContentAlignment="Left" Background="Transparent" Margin="0,0,0,7"/>
                    <Border Height="1" Background="#282D3D" Margin="5,18,5,18"/>
                    <TextBlock Text="QUICK LAUNCH" FontSize="9" Foreground="#747D93" Margin="9,0,0,11"/>
                    <Button x:Name="OlvNavButton" Content="✦   OLV 앱 실행" HorizontalContentAlignment="Left" Background="#513C78" Margin="0,0,0,7"/>
                    <Button x:Name="StopOlvNavButton" Content="■   OLV 앱 완전 종료" HorizontalContentAlignment="Left" Background="#49333D" Margin="0,0,0,7"/>
                    <Button x:Name="OpenMioNavButton" Content="◉   미오 채팅 열기" HorizontalContentAlignment="Left" Background="Transparent" Margin="0,0,0,7"/>
                    <Button x:Name="HideToTrayButton" Content="↓   숨김 트레이로 보내기" HorizontalContentAlignment="Left" Background="#292E40" Margin="0,8,0,7"/>
                </StackPanel>
                <Border Grid.Row="2" Background="#191D2A" CornerRadius="12" Padding="12">
                    <StackPanel>
                        <TextBlock Text="LOCAL SERVICES" Foreground="#BCA5F0" FontSize="9" FontWeight="Bold"/>
                        <TextBlock Text="이 PC에서 실행되는 서비스만 제어해." Foreground="#9AA2B5" FontSize="10" TextWrapping="Wrap" Margin="0,6,0,0"/>
                        <TextBlock Text="MIO Control Center  ·  1.5.2" Foreground="#697287" FontSize="8" Margin="0,10,0,0"/>
                    </StackPanel>
                </Border>
            </Grid>
        </Border>

        <!-- MAIN HEADER -->
        <Grid Grid.Column="1" Grid.Row="0" Margin="25,17,22,10">
            <Grid.ColumnDefinitions>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="Auto"/>
            </Grid.ColumnDefinitions>
            <StackPanel VerticalAlignment="Center">
                <TextBlock x:Name="PageTitle" Text="대시보드" FontSize="23" FontWeight="Bold" Foreground="#F5F1FC"/>
                <TextBlock x:Name="PageSubtitle" Text="미오를 실행하고 현재 상태를 한눈에 확인해." FontSize="11" Foreground="#939BAE" Margin="0,4,0,0"/>
            </StackPanel>
            <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                <Ellipse Width="8" Height="8" Fill="#78D9AA" Margin="0,0,8,0"/>
                <TextBlock x:Name="OverallStatus" Text="상태 확인 중" Foreground="#AAB1C3" FontSize="11" VerticalAlignment="Center"/>
            </StackPanel>
        </Grid>

        <!-- MAIN PAGE CONTENT -->
        <Grid Grid.Column="1" Grid.Row="1" Margin="25,0,22,22">
            <Grid x:Name="DashboardPage" Visibility="Visible">
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                </Grid.RowDefinitions>
                <Border Background="#1A1B2A" CornerRadius="17" Padding="20">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <StackPanel VerticalAlignment="Center">
                            <TextBlock Text="안녕, 찬아." FontSize="26" FontWeight="Bold" Foreground="#F6F1FF"/>
                            <TextBlock Text="미오를 만날 준비가 되었어요." FontSize="12" Foreground="#B7AEC9" Margin="0,6,0,0"/>
                            <TextBlock Text="필요한 서비스만 실행하고 편하게 사용하면 돼." FontSize="10" Foreground="#858DA2" Margin="0,4,0,0"/>
                        </StackPanel>
                        <StackPanel Grid.Column="1" VerticalAlignment="Center" Width="142">
                            <Button x:Name="StartAllButton" Content="▶   전체 실행" Background="#7757C8" Margin="0,0,0,8"/>
                            <Button x:Name="StopAllButton" Content="■   전체 종료" Background="#343747"/>
                        </StackPanel>
                    </Grid>
                </Border>

                <Grid Grid.Row="1" Margin="0,15,0,0">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="*"/>
                    </Grid.ColumnDefinitions>
                    <Border Grid.Column="0" Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="15" Margin="0,0,7,0">
                        <StackPanel>
                            <TextBlock Text="LOCAL LLM" FontSize="9" Foreground="#8E96AA" FontWeight="Bold"/>
                            <TextBlock Text="Ollama" FontSize="17" FontWeight="SemiBold" Margin="0,7,0,2"/>
                            <TextBlock Text="로컬 모델 · 11434" FontSize="10" Foreground="#929AAF"/>
                            <TextBlock x:Name="OllamaCardStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold" Margin="0,12,0,0"/>
                        </StackPanel>
                    </Border>
                    <Border Grid.Column="1" Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="15" Margin="4,0,4,0">
                        <StackPanel>
                            <TextBlock Text="VOICE ENGINE" FontSize="9" Foreground="#8E96AA" FontWeight="Bold"/>
                            <TextBlock Text="GPT-SoVITS" FontSize="17" FontWeight="SemiBold" Margin="0,7,0,2"/>
                            <TextBlock Text="Korean TTS · 9880" FontSize="10" Foreground="#929AAF"/>
                            <TextBlock x:Name="TtsCardStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold" Margin="0,12,0,0"/>
                        </StackPanel>
                    </Border>
                    <Border Grid.Column="2" Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="15" Margin="7,0,0,0">
                        <StackPanel>
                            <TextBlock Text="MIO BACKEND" FontSize="9" Foreground="#8E96AA" FontWeight="Bold"/>
                            <TextBlock Text="Development" FontSize="17" FontWeight="SemiBold" Margin="0,7,0,2"/>
                            <TextBlock Text="Web + Backend · 12394" FontSize="10" Foreground="#929AAF"/>
                            <TextBlock x:Name="MioCardStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold" Margin="0,12,0,0"/>
                        </StackPanel>
                    </Border>
                </Grid>

                <Grid Grid.Row="2" Margin="0,16,0,0">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="1.12*"/>
                        <ColumnDefinition Width="0.88*"/>
                    </Grid.ColumnDefinitions>
                    <Border Grid.Column="0" Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="17" Margin="0,0,7,0">
                        <StackPanel>
                            <TextBlock Text="QUICK ACTIONS" FontSize="9" Foreground="#9B91B2" FontWeight="Bold"/>
                            <TextBlock Text="빠른 실행" FontSize="16" FontWeight="SemiBold" Margin="0,5,0,13"/>
                            <Grid Margin="0,0,0,8">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                                <Button x:Name="OlvAppButton" Grid.Column="0" Content="OLV 앱 실행" Background="#62479A" Padding="6,10" Margin="0,0,4,0"/>
                                <Button x:Name="StopOlvAppButton" Grid.Column="1" Content="OLV 앱 완전 종료" Background="#49333D" Padding="6,10" Margin="4,0,0,0"/>
                            </Grid>
                            <Button x:Name="OpenMioButton" Content="미오 채팅 / Appearance Studio 열기 ↗" Background="#34294D" HorizontalContentAlignment="Center" Margin="0,0,0,8"/>
                            <Button x:Name="BuildButton" Content="웹 UI 빌드" Background="#282B3A" HorizontalContentAlignment="Center"/>
                            <TextBlock Text="OLV Desktop App 실행 파일을 설정에서 한 번 지정하면 다음부터 버튼으로 바로 실행할 수 있어." FontSize="10" Foreground="#858DA2" TextWrapping="Wrap" Margin="0,13,0,0"/>
                        </StackPanel>
                    </Border>
                    <Border Grid.Column="1" Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="17" Margin="7,0,0,0">
                        <StackPanel>
                            <TextBlock Text="STARTUP PROFILE" FontSize="9" Foreground="#9B91B2" FontWeight="Bold"/>
                            <TextBlock Text="실행 설정" FontSize="16" FontWeight="SemiBold" Margin="0,5,0,12"/>
                            <TextBlock x:Name="AsrSummary" Text="음성 입력: 활성화" FontSize="11" Foreground="#D9D2E8"/>
                            <TextBlock Text="LLM 모델은 설정에서 전환" FontSize="10" Foreground="#929AAF" Margin="0,7,0,0"/>
                            <TextBlock Text="개발 서버: 12394" FontSize="10" Foreground="#929AAF" Margin="0,5,0,0"/>
                            <TextBlock Text="실사용 서버 12393은 보호" FontSize="10" Foreground="#78D9AA" Margin="0,5,0,0"/>
                            <Button x:Name="GoSettingsButton" Content="설정 확인 →" Background="#282B3A" HorizontalAlignment="Left" Margin="0,14,0,0"/>
                        </StackPanel>
                    </Border>
                </Grid>
            </Grid>

            <ScrollViewer x:Name="ServicesPage" Visibility="Collapsed" VerticalScrollBarVisibility="Auto">
                <StackPanel>
                    <TextBlock Text="서비스 상태" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,13"/>
                    <Border Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="16" Margin="0,0,0,10">
                        <Grid>
                            <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                            <StackPanel>
                                <TextBlock Text="Ollama · Local LLM" FontSize="15" FontWeight="SemiBold"/>
                                <TextBlock Text="API 11434 · 이미 실행 중이면 기존 인스턴스를 재사용해." FontSize="10" Foreground="#929AAF" Margin="0,5,0,8"/>
                                <TextBlock x:Name="OllamaServiceStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold"/>
                            </StackPanel>
                            <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                                <Button x:Name="StartOllamaButton" Content="실행" Background="#7757C8" Margin="0,0,7,0"/>
                                <Button x:Name="StopOllamaButton" Content="종료" Background="#343747"/>
                            </StackPanel>
                        </Grid>
                    </Border>
                    <Border Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="16" Margin="0,0,0,10">
                        <Grid>
                            <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                            <StackPanel>
                                <TextBlock Text="GPT-SoVITS · Korean TTS" FontSize="15" FontWeight="SemiBold"/>
                                <TextBlock Text="API 9880 · runtime\\python.exe + api_v2.py를 사용해 실행해." FontSize="10" Foreground="#929AAF" Margin="0,5,0,8"/>
                                <TextBlock x:Name="TtsServiceStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold"/>
                            </StackPanel>
                            <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                                <Button x:Name="StartTtsButton" Content="실행" Background="#7757C8" Margin="0,0,7,0"/>
                                <Button x:Name="StopTtsButton" Content="종료" Background="#343747"/>
                            </StackPanel>
                        </Grid>
                    </Border>
                    <Border Background="#151925" BorderBrush="#292E40" BorderThickness="1" CornerRadius="13" Padding="16" Margin="0,0,0,10">
                        <Grid>
                            <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                            <StackPanel>
                                <TextBlock Text="MIO · Development Backend" FontSize="15" FontWeight="SemiBold"/>
                                <TextBlock Text="API 12394 · run_mio_dev.py · 음성 입력 옵션 유지" FontSize="10" Foreground="#929AAF" Margin="0,5,0,8"/>
                                <TextBlock x:Name="MioServiceStatus" Text="확인 중" Foreground="#AAB1C3" FontSize="11" FontWeight="SemiBold"/>
                            </StackPanel>
                            <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                                <Button x:Name="StartMioButton" Content="실행" Background="#7757C8" Margin="0,0,7,0"/>
                                <Button x:Name="StopMioButton" Content="종료" Background="#343747"/>
                            </StackPanel>
                        </Grid>
                    </Border>
                    <Border Background="#191D2A" CornerRadius="11" Padding="13" Margin="0,7,0,0">
                        <TextBlock Text="안전 규칙: 12393 실사용 서버는 절대 종료하지 않아. 12394 개발 서버와 확인된 GPT-SoVITS / Ollama만 종료해." Foreground="#D4B979" FontSize="10" TextWrapping="Wrap"/>
                    </Border>
                </StackPanel>
            </ScrollViewer>

            <ScrollViewer x:Name="SettingsPage" Visibility="Collapsed" VerticalScrollBarVisibility="Auto">
                <StackPanel>
                    <TextBlock Text="MIO 개발 환경" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,12"/>
                    <TextBlock Text="MIO Web 개발 사본" Foreground="#AAB1C3" FontSize="10" Margin="0,0,0,5"/>
                    <DockPanel Margin="0,0,0,10">
                        <Button x:Name="BrowseProjectButton" Content="찾아보기" DockPanel.Dock="Right" Background="#343747" Margin="8,0,0,0"/>
                        <TextBox x:Name="ProjectRootBox"/>
                    </DockPanel>
                    <TextBlock Text="MIO Python 실행 파일" Foreground="#AAB1C3" FontSize="10" Margin="0,0,0,5"/>
                    <DockPanel Margin="0,0,0,14">
                        <Button x:Name="BrowsePythonButton" Content="찾아보기" DockPanel.Dock="Right" Background="#343747" Margin="8,0,0,0"/>
                        <TextBox x:Name="PythonExeBox"/>
                    </DockPanel>

                    <Border Height="1" Background="#292E40" Margin="0,0,0,15"/>
                    <TextBlock Text="GPT-SoVITS" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,5"/>
                    <TextBlock Text="이 폴더에서 runtime\\python.exe, api_v2.py, 설정 파일을 자동으로 찾아 실행해." Foreground="#858DA2" FontSize="10" TextWrapping="Wrap" Margin="0,0,0,8"/>
                    <DockPanel Margin="0,0,0,14">
                        <Button x:Name="BrowseGptRootButton" Content="폴더 선택" DockPanel.Dock="Right" Background="#343747" Margin="8,0,0,0"/>
                        <TextBox x:Name="GptRootBox"/>
                    </DockPanel>

                    <Border Height="1" Background="#292E40" Margin="0,0,0,15"/>
                    <TextBlock Text="OLV Desktop App" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,5"/>
                    <TextBlock Text="Open-LLM-VTuber Desktop App의 실행 파일 또는 바로가기를 한 번 지정해 줘. 이후 대시보드 버튼으로 바로 실행할 수 있어." Foreground="#858DA2" FontSize="10" TextWrapping="Wrap" Margin="0,0,0,9"/>
                    <DockPanel Margin="0,0,0,9">
                        <Button x:Name="BrowseOlvAppButton" Content="앱 선택" DockPanel.Dock="Right" Background="#62479A" Margin="8,0,0,0"/>
                        <TextBox x:Name="OlvAppPathBox"/>
                    </DockPanel>
                    <TextBlock Text="추가 실행 인자 (필요할 때만 입력)" Foreground="#AAB1C3" FontSize="10" Margin="0,0,0,5"/>
                    <TextBox x:Name="OlvAppArgsBox" Margin="0,0,0,14"/>
                    <TextBlock Text="OLV Desktop App의 실제 .exe 경로는 설치 방식에 따라 다를 수 있어. 설치된 앱의 실행 파일이나 바로가기를 선택해 줘." Foreground="#D4B979" FontSize="10" TextWrapping="Wrap" Margin="0,0,0,14"/>

                    <Border Height="1" Background="#292E40" Margin="0,0,0,15"/>
                    <TextBlock Text="실행 옵션" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,7"/>
                    <CheckBox x:Name="AsrEnabledCheck" Content="MIO 음성 입력(ASR) 활성화 — 기본 ON"/>
                    <TextBlock Text="체크를 해제한 경우에만 --no-asr 옵션을 전달해." Foreground="#858DA2" FontSize="10" TextWrapping="Wrap" Margin="0,0,0,10"/>
                    <StackPanel Margin="0,0,0,16">
                        <TextBlock Text="LLM 모델 · 개발 서버 12394" Foreground="#AAB1C3" FontSize="10" Margin="0,0,0,5"/>
                        <DockPanel LastChildFill="True">
                            <Button x:Name="ApplyLlmModelButton" Content="전환" DockPanel.Dock="Right" IsEnabled="False" Background="#7757C8" Margin="6,0,0,0"/>
                            <Button x:Name="LlmRefreshButton" Content="목록 새로고침" DockPanel.Dock="Right" Background="#343747" Margin="6,0,0,0"/>
                            <ComboBox x:Name="LlmModelPicker" Style="{StaticResource LlmModelPickerStyle}" IsEnabled="False" MinHeight="27"/>
                        </DockPanel>
                        <TextBlock x:Name="LlmModelSummary" Foreground="#AAB1C3" FontSize="10" Margin="0,5,0,0" TextWrapping="Wrap"/>
                        <TextBlock x:Name="LlmModelStatus" Text="12394 모델 API에 연결하는 중…" Foreground="#929AAF" FontSize="10" Margin="0,5,0,0" TextWrapping="Wrap"/>
                    </StackPanel>
                    <TextBlock Text="Ollama 실행 파일 (PATH에 등록되어 있으면 ollama 그대로 사용)" Foreground="#AAB1C3" FontSize="10" Margin="0,0,0,5"/>
                    <TextBox x:Name="OllamaExeBox" Margin="0,0,0,16"/>

                    <Border Height="1" Background="#292E40" Margin="0,0,0,15"/>
                    <TextBlock Text="창 닫기 동작" FontSize="17" FontWeight="SemiBold" Margin="0,0,0,7"/>
                    <CheckBox x:Name="CloseToTrayCheck" Content="X 버튼을 누르면 종료하지 않고 시스템 트레이로 최소화"/>
                    <Button x:Name="WindowsTraySettingsButton" Content="Windows 숨김 아이콘 설정 열기" HorizontalAlignment="Left" Margin="0,6,0,10"/>
                    <TextBlock Text="Windows 기타 시스템 트레이 아이콘에서 숨겨진 아이콘 메뉴를 켜고 MIO 항목을 끄면 ∧ 목록에 들어갑니다. 위치는 Windows가 결정합니다." Foreground="#B8C0D0" FontSize="11" TextWrapping="Wrap" Margin="0,0,0,8"/>
                    <TextBlock Text="체크 해제 시 Control Center만 완전히 종료돼. 실행 중인 Ollama, GPT-SoVITS, MIO 서비스는 계속 실행돼." Foreground="#858DA2" FontSize="10" TextWrapping="Wrap" Margin="0,0,0,14"/>

                    <StackPanel Orientation="Horizontal" Margin="0,4,0,18">
                        <Button x:Name="SaveSettingsButton" Content="설정 저장" Background="#7757C8" Margin="0,0,9,0"/>
                        <Button x:Name="ResetSettingsButton" Content="기본값 복원" Background="#343747"/>
                    </StackPanel>
                </StackPanel>
            </ScrollViewer>
        </Grid>

        <!-- ALWAYS-ON MULTI-PANE LIVE LOG CONSOLE -->
        <Border Grid.Column="2" Grid.RowSpan="2" Background="#11151F" BorderBrush="#242838" BorderThickness="1,0,0,0" Padding="12,15,12,12">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>
                <Grid Grid.Row="0" Margin="2,0,2,11">
                    <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                    <StackPanel>
                        <TextBlock Text="LIVE CONSOLE" FontSize="12" FontWeight="Bold" Foreground="#F2ECFF"/>
                        <TextBlock Text="여러 서비스 로그를 동시에 확인" FontSize="9" Foreground="#858DA2" Margin="0,3,0,0"/>
                    </StackPanel>
                    <Border Grid.Column="1" Background="#20362F" CornerRadius="8" Padding="8,4" VerticalAlignment="Center">
                        <StackPanel Orientation="Horizontal">
                            <Ellipse Width="6" Height="6" Fill="#78D9AA" Margin="0,0,5,0"/>
                            <TextBlock Text="LIVE" FontSize="8" Foreground="#A9E8C8" FontWeight="Bold"/>
                        </StackPanel>
                    </Border>
                </Grid>

                <Grid Grid.Row="1">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="*"/>
                    </Grid.ColumnDefinitions>
                    <Grid.RowDefinitions>
                        <RowDefinition Height="*"/>
                        <RowDefinition Height="*"/>
                        <RowDefinition Height="*"/>
                    </Grid.RowDefinitions>

                    <Border Grid.Row="0" Grid.Column="0" Background="#171B27" BorderBrush="#30364A" BorderThickness="1" CornerRadius="9" Padding="7" Margin="0,0,4,4">
                        <Grid>
                            <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/></Grid.RowDefinitions>
                            <Grid Grid.Row="0" Margin="2,0,0,4">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                                <TextBlock Text="MIO BACKEND" FontSize="9" FontWeight="Bold" Foreground="#CBB8FF" VerticalAlignment="Center"/>
                                <StackPanel Grid.Column="1" Orientation="Horizontal">
                                    <Button x:Name="CopyMioLogButton" Content="복사" ToolTip="현재 표시된 로그 전체 복사" Background="#343A50" Padding="6,2" FontSize="9" Height="21" MinWidth="35" Margin="0,0,4,0"/>
                                    <Button x:Name="ClearMioLogButton" Content="초기화" Background="#49333D" Padding="6,2" FontSize="8" Height="21" MinWidth="42"/>
                                </StackPanel>
                            </Grid>
                            <TextBox x:Name="MioLogText" Grid.Row="1" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap"
                                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                                     FontFamily="Consolas" FontSize="8" Background="#090B11" Foreground="#D5D9E5"
                                     BorderBrush="#292E40" Padding="6"/>
                        </Grid>
                    </Border>

                    <Border Grid.Row="0" Grid.Column="1" Background="#171B27" BorderBrush="#30364A" BorderThickness="1" CornerRadius="9" Padding="7" Margin="4,0,0,4">
                        <Grid>
                            <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/></Grid.RowDefinitions>
                            <Grid Grid.Row="0" Margin="2,0,0,4">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                                <TextBlock Text="GPT-SOVITS" FontSize="9" FontWeight="Bold" Foreground="#CBB8FF" VerticalAlignment="Center"/>
                                <StackPanel Grid.Column="1" Orientation="Horizontal">
                                    <Button x:Name="CopyGptLogButton" Content="복사" ToolTip="현재 표시된 로그 전체 복사" Background="#343A50" Padding="6,2" FontSize="9" Height="21" MinWidth="35" Margin="0,0,4,0"/>
                                    <Button x:Name="ClearGptLogButton" Content="초기화" Background="#49333D" Padding="6,2" FontSize="8" Height="21" MinWidth="42"/>
                                </StackPanel>
                            </Grid>
                            <TextBox x:Name="GptLogText" Grid.Row="1" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap"
                                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                                     FontFamily="Consolas" FontSize="8" Background="#090B11" Foreground="#D5D9E5"
                                     BorderBrush="#292E40" Padding="6"/>
                        </Grid>
                    </Border>

                    <Border Grid.Row="1" Grid.Column="0" Background="#171B27" BorderBrush="#30364A" BorderThickness="1" CornerRadius="9" Padding="7" Margin="0,4,4,4">
                        <Grid>
                            <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/></Grid.RowDefinitions>
                            <Grid Grid.Row="0" Margin="2,0,0,4">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                                <TextBlock Text="OLLAMA" FontSize="9" FontWeight="Bold" Foreground="#CBB8FF" VerticalAlignment="Center"/>
                                <StackPanel Grid.Column="1" Orientation="Horizontal">
                                    <Button x:Name="CopyOllamaLogButton" Content="복사" ToolTip="현재 표시된 로그 전체 복사" Background="#343A50" Padding="6,2" FontSize="9" Height="21" MinWidth="35" Margin="0,0,4,0"/>
                                    <Button x:Name="ClearOllamaLogButton" Content="초기화" Background="#49333D" Padding="6,2" FontSize="8" Height="21" MinWidth="42"/>
                                </StackPanel>
                            </Grid>
                            <TextBox x:Name="OllamaLogText" Grid.Row="1" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap"
                                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                                     FontFamily="Consolas" FontSize="8" Background="#090B11" Foreground="#D5D9E5"
                                     BorderBrush="#292E40" Padding="6"/>
                        </Grid>
                    </Border>

                    <Border Grid.Row="1" Grid.Column="1" Background="#171B27" BorderBrush="#30364A" BorderThickness="1" CornerRadius="9" Padding="7" Margin="4,4,0,4">
                        <Grid>
                            <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/></Grid.RowDefinitions>
                            <Grid Grid.Row="0" Margin="2,0,0,4">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                                <TextBlock Text="WEB BUILD" FontSize="9" FontWeight="Bold" Foreground="#CBB8FF" VerticalAlignment="Center"/>
                                <StackPanel Grid.Column="1" Orientation="Horizontal">
                                    <Button x:Name="CopyBuildLogButton" Content="복사" ToolTip="현재 표시된 로그 전체 복사" Background="#343A50" Padding="6,2" FontSize="9" Height="21" MinWidth="35" Margin="0,0,4,0"/>
                                    <Button x:Name="ClearBuildLogButton" Content="초기화" Background="#49333D" Padding="6,2" FontSize="8" Height="21" MinWidth="42"/>
                                </StackPanel>
                            </Grid>
                            <TextBox x:Name="BuildLogText" Grid.Row="1" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap"
                                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                                     FontFamily="Consolas" FontSize="8" Background="#090B11" Foreground="#D5D9E5"
                                     BorderBrush="#292E40" Padding="6"/>
                        </Grid>
                    </Border>

                    <Border Grid.Row="2" Grid.Column="0" Grid.ColumnSpan="2" Background="#171B27" BorderBrush="#30364A" BorderThickness="1" CornerRadius="9" Padding="7" Margin="0,4,0,0">
                        <Grid>
                            <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="*"/></Grid.RowDefinitions>
                            <Grid Grid.Row="0" Margin="2,0,0,4">
                                <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
                                <TextBlock Text="LAUNCHER" FontSize="9" FontWeight="Bold" Foreground="#CBB8FF" VerticalAlignment="Center"/>
                                <StackPanel Grid.Column="1" Orientation="Horizontal">
                                    <Button x:Name="CopyLauncherLogButton" Content="복사" ToolTip="현재 표시된 로그 전체 복사" Background="#343A50" Padding="6,2" FontSize="9" Height="21" MinWidth="35" Margin="0,0,4,0"/>
                                    <Button x:Name="ClearLauncherLogButton" Content="초기화" Background="#49333D" Padding="6,2" FontSize="8" Height="21" MinWidth="42"/>
                                </StackPanel>
                            </Grid>
                            <TextBox x:Name="LauncherLogText" Grid.Row="1" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap"
                                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                                     FontFamily="Consolas" FontSize="8" Background="#090B11" Foreground="#D5D9E5"
                                     BorderBrush="#292E40" Padding="6"/>
                        </Grid>
                    </Border>
                </Grid>

                <Grid Grid.Row="2" Margin="1,9,1,0">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="Auto"/>
                        <ColumnDefinition Width="Auto"/>
                    </Grid.ColumnDefinitions>
                    <TextBlock Text="각 패널 독립 표시 · 패널별/전체 초기화 · 2초마다 갱신 · 최근 45줄" FontSize="8" Foreground="#747D93" VerticalAlignment="Center"/>
                    <Button x:Name="ClearAllLogsButton" Grid.Column="1" Content="전체 초기화" Background="#49333D" Padding="9,5" FontSize="9" Margin="0,0,6,0"/>
                    <Button x:Name="RefreshLogButton" Grid.Column="2" Content="↻" Background="#292E40" Padding="9,5" FontSize="11"/>
                </Grid>
            </Grid>
        </Border>
    </Grid>
</Window>
'@

# Validate XAML before handing it to WPF.
try {
    $reader = New-Object System.Xml.XmlNodeReader $xaml
    $script:Window = [Windows.Markup.XamlReader]::Load($reader)
} catch {
    [System.Windows.MessageBox]::Show(
        "화면을 불러오지 못했습니다.`n$($_.Exception.Message)",
        "MIO Control Center",
        [System.Windows.MessageBoxButton]::OK,
        [System.Windows.MessageBoxImage]::Error
    ) | Out-Null
    exit 1
}

# Navigation
$script:Window.FindName("HideToTrayButton").Add_Click({ Hide-ControlCenterToTray })
$script:Window.FindName("WindowsTraySettingsButton").Add_Click({
    try { Start-Process "ms-settings:taskbar" }
    catch { Write-Log "Windows 작업 표시줄 설정을 열지 못했습니다: $($_.Exception.Message)" "WARN" }
})
$script:Window.FindName("DashboardNav").Add_Click({ Set-Page "Dashboard" })
$script:Window.FindName("ServicesNav").Add_Click({ Set-Page "Services" })
$script:Window.FindName("SettingsNav").Add_Click({ Set-Page "Settings" })
$script:Window.FindName("GoSettingsButton").Add_Click({ Set-Page "Settings" })

# Launch actions
$script:Window.FindName("StartAllButton").Add_Click({ Start-All })
$script:Window.FindName("StopAllButton").Add_Click({ Stop-All })
$script:Window.FindName("StartOllamaButton").Add_Click({ Start-Ollama })
$script:Window.FindName("StopOllamaButton").Add_Click({ Stop-ServiceProcess "ollama" })
$script:Window.FindName("StartTtsButton").Add_Click({ Start-GptSovits })
$script:Window.FindName("StopTtsButton").Add_Click({ Stop-ServiceProcess "gpt" })
$script:Window.FindName("StartMioButton").Add_Click({ Start-Mio })
$script:Window.FindName("StopMioButton").Add_Click({ Stop-ServiceProcess "mio" })
$script:Window.FindName("BuildButton").Add_Click({ Start-WebBuild })
$script:Window.FindName("OlvAppButton").Add_Click({ Start-OlvDesktopApp })
$script:Window.FindName("OlvNavButton").Add_Click({ Start-OlvDesktopApp })
$script:Window.FindName("StopOlvAppButton").Add_Click({ Stop-OlvDesktopApp })
$script:Window.FindName("StopOlvNavButton").Add_Click({ Stop-OlvDesktopApp })
$script:Window.FindName("OpenMioButton").Add_Click({
    try { Start-Process ([string]$script:Config.MioUrl) }
    catch { Write-Log "미오 채팅을 열지 못했습니다: $($_.Exception.Message)" "ERROR" }
})
$script:Window.FindName("OpenMioNavButton").Add_Click({
    try { Start-Process ([string]$script:Config.MioUrl) }
    catch { Write-Log "미오 채팅을 열지 못했습니다: $($_.Exception.Message)" "ERROR" }
})

# Logs
$script:Window.FindName("RefreshLogButton").Add_Click({ Refresh-LogView })
$script:Window.FindName("ClearAllLogsButton").Add_Click({ Clear-AllLogPanes })
$script:Window.FindName("CopyMioLogButton").Add_Click({ Copy-LogPane -ControlName "MioLogText" -DisplayName "MIO Backend" })
$script:Window.FindName("ClearMioLogButton").Add_Click({ Clear-LogPane -FileName "mio-backend.log" -ControlName "MioLogText" -DisplayName "MIO Backend" })
$script:Window.FindName("CopyGptLogButton").Add_Click({ Copy-LogPane -ControlName "GptLogText" -DisplayName "GPT-SoVITS" })
$script:Window.FindName("ClearGptLogButton").Add_Click({ Clear-LogPane -FileName "gpt-sovits.log" -ControlName "GptLogText" -DisplayName "GPT-SoVITS" })
$script:Window.FindName("CopyOllamaLogButton").Add_Click({ Copy-LogPane -ControlName "OllamaLogText" -DisplayName "Ollama" })
$script:Window.FindName("ClearOllamaLogButton").Add_Click({ Clear-LogPane -FileName "ollama.log" -ControlName "OllamaLogText" -DisplayName "Ollama" })
$script:Window.FindName("CopyBuildLogButton").Add_Click({ Copy-LogPane -ControlName "BuildLogText" -DisplayName "Web Build" })
$script:Window.FindName("ClearBuildLogButton").Add_Click({ Clear-LogPane -FileName "web-build.log" -ControlName "BuildLogText" -DisplayName "Web Build" })
$script:Window.FindName("CopyLauncherLogButton").Add_Click({ Copy-LogPane -ControlName "LauncherLogText" -DisplayName "Launcher" })
$script:Window.FindName("ClearLauncherLogButton").Add_Click({ Clear-LogPane -FileName "launcher.log" -ControlName "LauncherLogText" -DisplayName "Launcher" })


# Settings
$script:Window.FindName("BrowseProjectButton").Add_Click({ Browse-FolderInto "ProjectRootBox" })
$script:Window.FindName("BrowsePythonButton").Add_Click({ Browse-FileInto "PythonExeBox" "Python 실행 파일|python.exe|모든 파일|*.*" })
$script:Window.FindName("BrowseGptRootButton").Add_Click({ Browse-FolderInto "GptRootBox" })
$script:Window.FindName("BrowseOlvAppButton").Add_Click({ Browse-FileInto "OlvAppPathBox" "OLV Desktop App|*.exe;*.lnk;*.bat;*.cmd;*.ps1|실행 파일|*.exe|바로가기|*.lnk|모든 파일|*.*" })
$script:Window.FindName("SaveSettingsButton").Add_Click({ Save-Settings })
$script:Window.FindName("ResetSettingsButton").Add_Click({
    $answer = [System.Windows.MessageBox]::Show(
        "경로와 옵션을 기본값으로 복원할까요?",
        "기본값 복원",
        [System.Windows.MessageBoxButton]::YesNo,
        [System.Windows.MessageBoxImage]::Question
    )
    if ($answer -eq [System.Windows.MessageBoxResult]::Yes) {
        $script:Config = [ordered]@{}
        foreach ($key in $script:DefaultConfig.Keys) { $script:Config[$key] = $script:DefaultConfig[$key] }
        Load-SettingsIntoUi
        Write-Log "설정 기본값을 불러왔습니다. 저장 버튼을 눌러 적용하세요."
    }
})

Load-SettingsIntoUi
$script:Window.FindName("AsrSummary").Text = if ([bool]$script:Config.AsrEnabled) { "음성 입력: 활성화" } else { "음성 입력: 비활성화" }
$script:Window.FindName("MioLogText").Text = "MIO 로그 대기 중...`r`n서비스를 실행하면 최근 로그가 표시됩니다."

$script:Timer = New-Object System.Windows.Threading.DispatcherTimer
$script:Timer.Interval = [TimeSpan]::FromSeconds(2)
$script:Timer.Add_Tick({
    Update-ServiceStatus
    Refresh-LogView
    $script:Window.FindName("AsrSummary").Text = if ([bool]$script:Config.AsrEnabled) { "음성 입력: 활성화" } else { "음성 입력: 비활성화" }
})
$script:Window.FindName("LlmModelPicker").Add_SelectionChanged({ Show-LlmModelStatus })
$script:Window.FindName("ApplyLlmModelButton").Add_Click({ Set-LlmModelFromPicker })
$script:Window.FindName("LlmRefreshButton").Add_Click({ Update-LlmModelStatus -Refresh })
$script:LlmTimer = [System.Windows.Threading.DispatcherTimer]::new()
$script:LlmTimer.Interval = [TimeSpan]::FromSeconds(2)
$script:LlmTimer.Add_Tick({ Update-LlmModelStatus })
Update-LlmModelStatus
$script:LlmTimer.Start()
$script:Timer.Start()

# Keep the WPF dispatcher running independently of window visibility.
$script:Application = [System.Windows.Application]::new()
$script:Application.ShutdownMode = [System.Windows.ShutdownMode]::OnExplicitShutdown
$script:Application.MainWindow = $script:Window
$windowIconPath = Join-Path $script:Root "MIO.ico"
if (Test-Path -LiteralPath $windowIconPath) {
    $script:Window.Icon = [System.Windows.Media.Imaging.BitmapFrame]::Create([uri]$windowIconPath)
}
Initialize-TrayIcon
$script:Window.Add_Closing({
    param($sender, $eventArgs)
    if (-not $script:AllowExit -and [bool]$script:Config.CloseToTray) {
        $eventArgs.Cancel = $true
        # Closing must finish before changing WPF window visibility.
        [void]$script:Window.Dispatcher.BeginInvoke([System.Action]{ Hide-ControlCenterToTray })
    }
})
$script:Window.Add_Closed({
    if ($script:Timer) { $script:Timer.Stop() }
    if ($script:LlmTimer) { $script:LlmTimer.Stop() }
    if ($script:LlmHttp) { $script:LlmHttp.Dispose() }
    if ($script:NotifyIcon) {
        $script:NotifyIcon.Visible = $false
        $script:NotifyIcon.Dispose()
        $script:NotifyIcon = $null
    }
    if ($script:TrayIconImage) { $script:TrayIconImage.Dispose(); $script:TrayIconImage = $null }
    Write-Log "Control Center를 종료합니다. 서비스는 유지합니다."
    $script:Application.Shutdown()
})
Write-Log "MIO Control Center 1.5.2 관리자 실행. 트레이 등록 요청 완료."
Update-ServiceStatus
Refresh-LogView
[void]$script:Application.Run($script:Window)
