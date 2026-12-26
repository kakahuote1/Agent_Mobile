# Read one image from stdin. Return UTF-8 JSON, without creating any files.
param([string]$Language = "zh-Hans-CN")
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

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($Language))
if ($null -eq $engine) {throw "Language unavailable"}
$buffer=[System.IO.MemoryStream]::new()
$stream=[Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$writer=[Windows.Storage.Streams.DataWriter]::new($stream.GetOutputStreamAt(0))
try {
    [Console]::OpenStandardInput().CopyTo($buffer)
    $writer.WriteBytes($buffer.ToArray())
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
    $buffer.Dispose()
}
