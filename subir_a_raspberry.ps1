# subir_a_raspberry.ps1 - Copia el proyecto SARA desde este PC a la Raspberry Pi.
#
# Uso (en PowerShell, dentro de C:\Modelo-SARA):
#   .\subir_a_raspberry.ps1                 # usa los valores por defecto de abajo
#   .\subir_a_raspberry.ps1 -Usuario sara   # otro usuario de la Raspberry
#
# Excluye __pycache__, venv y debug.log para no pisar archivos propios de la Pi.

param(
    [string]$Usuario = "sara2",              # usuario creado al instalar Raspberry Pi OS
    [string]$IP      = "sara2.local",        # nombre de la Raspberry (o su IP: 192.168.1.125)
    [string]$Destino = "~/Modelo-SARA"       # carpeta del proyecto en la Raspberry
)

$ErrorActionPreference = "Stop"
$origen  = $PSScriptRoot
$paquete = Join-Path $env:TEMP "sara_proyecto.tar.gz"

Write-Host "Empaquetando $origen ..."
tar.exe -czf $paquete --exclude=__pycache__ --exclude=venv --exclude=./sara_web/datos --exclude=debug.log --exclude=*.ps1 -C $origen .
if ($LASTEXITCODE -ne 0) { throw "Fallo al empaquetar" }

Write-Host "Enviando a ${Usuario}@${IP} ..."
scp $paquete "${Usuario}@${IP}:/tmp/sara_proyecto.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "Fallo scp (revisa usuario/IP/contrasena)" }

ssh "${Usuario}@${IP}" "mkdir -p $Destino && tar -xzf /tmp/sara_proyecto.tar.gz -C $Destino && rm /tmp/sara_proyecto.tar.gz && ls $Destino"
if ($LASTEXITCODE -ne 0) { throw "Fallo al descomprimir en la Raspberry" }

Remove-Item $paquete
Write-Host "Listo: proyecto copiado en ${Usuario}@${IP}:$Destino"
