# Single PNG or framed input. Return one JSON array per image. No files.
param([string]$Language = "zh-Hans-CN", [switch]$Worker)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataWriter, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$taskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() |
   Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetGenericArguments().Count -eq 1 -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' } |
   Select-Object -First 1

function Wait-ImageOperation($operation,[Type]$type) {
    $task=$taskMethod.MakeGenericMethod($type).Invoke($null,@($operation))
    if (-not $task.Wait(6000)) {throw "Operation timed out"}
    return $task.GetAwaiter().GetResult()
}

$engines = @{}
function Invoke-LocalOcr([byte[]]$bytes, [string]$tag) {
    if (!$engines.ContainsKey($tag)) {
        $newEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag))
        if ($null -eq $newEngine) {throw "Language unavailable"}
        if ($engines.Count -ge 4) { $engines.Clear() }
        $engines[$tag] = $newEngine
    }
    $engine = $engines[$tag]
    $stream=[Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
    $writer=[Windows.Storage.Streams.DataWriter]::new($stream.GetOutputStreamAt(0))
    try {
        $writer.WriteBytes($bytes)
        Wait-ImageOperation $writer.StoreAsync() ([uint32]) | Out-Null
        $stream.Seek(0)
        $decoder=Wait-ImageOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp=Wait-ImageOperation $decoder.GetSoftwareBitmapAsync() ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result=Wait-ImageOperation $engine.RecognizeAsync($bmp) ([Windows.Media.Ocr.OcrResult])
        $rows=@(foreach($line in $result.Lines) {
            if (!$line.Words.Count) {continue}
            $x=$bmp.PixelWidth; $y=$bmp.PixelHeight; $r=0; $b=0
            foreach($word in $line.Words){
                $box=$word.BoundingRect
                $x=[Math]::Min([double]$x,$box.X); $y=[Math]::Min([double]$y,$box.Y)
                $r=[Math]::Max([double]$r,($box.X+$box.Width)); $b=[Math]::Max([double]$b,($box.Y+$box.Height))
            }
            [pscustomobject]@{text=$line.Text; bounds=@($x,$y,$r,$b)}
        })
        ConvertTo-Json -InputObject $rows -Depth 4 -Compress
    } finally {
        if ($bmp) { $bmp.Dispose() }
        $writer.Dispose()
        $stream.Dispose()
    }
}

if (!$Worker) {
    $buffer = [System.IO.MemoryStream]::new()
    try {
        [Console]::OpenStandardInput().CopyTo($buffer)
        Invoke-LocalOcr $buffer.ToArray() $Language
    } finally { $buffer.Dispose() }
    exit
}

[Console]::Out.WriteLine("AMOCR1")
[Console]::Out.Flush()
$reader = [System.IO.BinaryReader]::new([Console]::OpenStandardInput())
try {
    while ($true) {
        try { $n = $reader.ReadInt32() } catch [System.IO.EndOfStreamException] {break}
        $length = $reader.ReadInt32()
        if ($n -lt 2 -or $n -gt 30 -or $length -le 0 -or $length -gt 32000000) {break}
        $tag = [System.Text.Encoding]::ASCII.GetString($reader.ReadBytes($n))
        $bytes = $reader.ReadBytes($length)
        if ($bytes.Length -ne $length) {break}
        [Console]::Out.WriteLine([string](Invoke-LocalOcr $bytes $tag))
        [Console]::Out.Flush()
        $bytes = $null
    }
} finally { $reader.Dispose() }
