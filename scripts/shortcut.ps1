# Creates one shortcut that starts the start page without a window. Called by src/steuer/startpage.py.
# Runs in Windows PowerShell 5.1. All paths come as arguments, so no character in them can change this script.
param(
    [Parameter(Mandatory)][string]$Shortcut,
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Starter,
    [Parameter(Mandatory)][string]$Picture,
    [Parameter(Mandatory)][string]$Icon,
    [switch]$Open
)
$ErrorActionPreference = 'Stop'

# An icon file is a list of pictures, and Windows reads them as PNG.
Add-Type -AssemblyName System.Drawing
$image = [Drawing.Image]::FromFile($Picture)
$parts = foreach ($size in 256, 64, 48, 32, 16) {
    $bitmap = New-Object Drawing.Bitmap $size, $size
    $canvas = [Drawing.Graphics]::FromImage($bitmap)
    $canvas.InterpolationMode = 'HighQualityBicubic'
    $canvas.PixelOffsetMode = 'HighQuality'
    $scale = $size / [Math]::Max($image.Width, $image.Height)
    $width, $height = ($image.Width * $scale), ($image.Height * $scale)
    $canvas.DrawImage($image, [Drawing.RectangleF]::new(($size - $width) / 2, ($size - $height) / 2, $width, $height))
    $canvas.Dispose()
    $png = New-Object IO.MemoryStream
    $bitmap.Save($png, [Drawing.Imaging.ImageFormat]::Png)
    $bitmap.Dispose()
    @{ Size = $size; Data = $png.ToArray() }
}
$image.Dispose()
$file = New-Object IO.MemoryStream
$out = New-Object IO.BinaryWriter $file
$out.Write([uint16]0); $out.Write([uint16]1); $out.Write([uint16]$parts.Count)
$start = 6 + 16 * $parts.Count
foreach ($part in $parts) {
    $side = [byte]($part.Size % 256)  # 0 stands for 256
    $out.Write($side); $out.Write($side); $out.Write([byte]0); $out.Write([byte]0)
    $out.Write([uint16]1); $out.Write([uint16]32); $out.Write([uint32]$part.Data.Length); $out.Write([uint32]$start)
    $start += $part.Data.Length
}
foreach ($part in $parts) { $out.Write([byte[]]$part.Data) }
$out.Flush()
[IO.File]::WriteAllBytes($Icon, $file.ToArray())

$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$link.TargetPath = $Python
$link.Arguments = "-I `"$Starter`"" + $(if ($Open) { ' --open' })
$link.WorkingDirectory = Split-Path -Parent $Python
$link.IconLocation = "$Icon,0"
$link.Save()
