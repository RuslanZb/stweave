param([string]$Source, [string]$Destination)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
[IO.Directory]::Move($Source, $Destination)
