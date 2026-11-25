# folderhost - one command to start everything.
#   .\start.ps1
#   .\start.ps1 --no-tunnel          local only
#   .\start.ps1 --root D:\Vivek\box  use a different folder
param([Parameter(ValueFromRemainingArguments = $true)] $Rest)

Set-Location $PSScriptRoot
python -m folderhost up @Rest
