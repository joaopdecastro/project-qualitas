; =====================================================================
;  Instalador do PROJECT (Qualitas Estrutural)
;  Instala na pasta do usuário (não pede administrador), cria atalhos,
;  e, na primeira abertura, o PROJECT mostra o assistente de conexão
;  com o Odoo (endereço, login e chave de API).
; =====================================================================
Unicode true
!define APP "PROJECT"
!ifndef VERSAO
  !define VERSAO "0.0.0"
!endif
!define EMPRESA "Qualitas Estrutural"
!ifndef STAGE
  !define STAGE "build/stage"
!endif
!ifndef SAIDA
  !define SAIDA "build/PROJECT-Instalador.exe"
!endif
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\PROJECT"

Name "${APP}"
OutFile "${SAIDA}"
InstallDir "$LOCALAPPDATA\Programs\PROJECT"
InstallDirRegKey HKCU "Software\PROJECT" "Pasta"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${APP} ${VERSAO} · ${EMPRESA}"
VIProductVersion "${VERSAO}.0"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "CompanyName" "${EMPRESA}"
VIAddVersionKey "FileDescription" "Instalador do ${APP}"
VIAddVersionKey "FileVersion" "${VERSAO}"
VIAddVersionKey "ProductVersion" "${VERSAO}"
VIAddVersionKey "LegalCopyright" "${EMPRESA}"

!include "MUI2.nsh"
!include "LogicLib.nsh"

!define MUI_ICON "${STAGE}/PROJECT.ico"
!define MUI_UNICON "${STAGE}/PROJECT.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${__FILEDIR__}/lateral.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "${__FILEDIR__}/lateral.bmp"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "${__FILEDIR__}/cabecalho.bmp"
!define MUI_ABORTWARNING

!define MUI_WELCOMEPAGE_TITLE "Bem-vindo ao PROJECT"
!define MUI_WELCOMEPAGE_TEXT "O PROJECT organiza as suas tarefas do Odoo por semana, com planejamento, backlog, calendário e a visão do escritório.$\r$\n$\r$\nO instalador copia tudo o que é preciso para este computador. Não é necessário instalar mais nada nem ter permissão de administrador.$\r$\n$\r$\nAo abrir pela primeira vez, o PROJECT vai pedir:$\r$\n  •  o endereço do Odoo$\r$\n  •  o seu e-mail de login$\r$\n  •  uma chave de API (o assistente mostra como criar)$\r$\n$\r$\nClique em Avançar para continuar."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "PROJECT instalado"
!define MUI_FINISHPAGE_TEXT "Pronto! O PROJECT ficou no Menu Iniciar e na Área de Trabalho.$\r$\n$\r$\nNa primeira abertura, siga o assistente para conectar ao Odoo."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Abrir o PROJECT agora"
!define MUI_FINISHPAGE_RUN_FUNCTION AbrirAgora
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "PortugueseBR"

; atualização silenciosa (o próprio PROJECT roda "instalador /S /ATUALIZAR /D=pasta"): reabre no fim
Function .onInstSuccess
  ${If} ${Silent}
    Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\PROJECT.pyw"'
  ${EndIf}
FunctionEnd

Function AbrirAgora
  Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\PROJECT.pyw"'
FunctionEnd

Section "PROJECT" SecPrincipal
  SectionIn RO
  SetOutPath "$INSTDIR"
  SetShellVarContext current
  InitPluginsDir

  ; fecha o PROJECT se estiver aberto (para atualizar)
  File "/oname=$PLUGINSDIR\fechar-project.ps1" "${__FILEDIR__}/fechar-project.ps1"
  nsExec::Exec 'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "$PLUGINSDIR\fechar-project.ps1" -Pasta "$INSTDIR"'
  Pop $0
  Sleep 600

  ; programa (as configurações e os dados do usuário nunca são sobrescritos)
  RMDir /r "$INSTDIR\lib"
  RMDir /r "$INSTDIR\pagina"
  File "${STAGE}/PROJECT.pyw"
  File "${STAGE}/project.py"
  File "${STAGE}/painel.py"
  File "${STAGE}/PROJECT.ico"
  File "${STAGE}/LEIA-ME.txt"
  File "${STAGE}/config.exemplo.ini"
  File /r "${STAGE}/pagina"
  File /r "${STAGE}/lib"
  ${IfNot} ${FileExists} "$INSTDIR\config.ini"
    CopyFiles /SILENT "$INSTDIR\config.exemplo.ini" "$INSTDIR\config.ini"
  ${EndIf}

  ; Python (motor do PROJECT)
!if /FileExists "${STAGE}/python/pythonw.exe"
  DetailPrint "Copiando o Python…"
  RMDir /r "$INSTDIR\python"
  File /r "${STAGE}/python"
!else
  ${IfNot} ${FileExists} "$INSTDIR\python\pythonw.exe"
    DetailPrint "Baixando o Python oficial (python.org, cerca de 11 MB)…"
    File "/oname=$PLUGINSDIR\baixar-python.ps1" "${__FILEDIR__}/baixar-python.ps1"
    nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "$PLUGINSDIR\baixar-python.ps1" -Destino "$INSTDIR"'
    Pop $0
    ${If} $0 == "2"
      MessageBox MB_ICONSTOP "O arquivo do Python baixado não passou na conferência de segurança. Tente instalar de novo." /SD IDOK
      Abort
    ${ElseIf} $0 != "0"
      MessageBox MB_ICONSTOP "Não consegui baixar o Python (python.org). Confira a conexão com a internet e tente de novo." /SD IDOK
      Abort
    ${EndIf}
  ${EndIf}
!endif

  ; atalhos
  CreateShortCut "$DESKTOP\PROJECT.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\PROJECT.pyw"' "$INSTDIR\PROJECT.ico" 0 SW_SHOWNORMAL "" "PROJECT · suas tarefas do Odoo"
  CreateDirectory "$SMPROGRAMS\PROJECT"
  CreateShortCut "$SMPROGRAMS\PROJECT\PROJECT.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\PROJECT.pyw"' "$INSTDIR\PROJECT.ico" 0 SW_SHOWNORMAL "" "PROJECT · suas tarefas do Odoo"
  CreateShortCut "$SMPROGRAMS\PROJECT\PROJECT (demonstração).lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\PROJECT.pyw" --demo' "$INSTDIR\PROJECT.ico" 0 SW_SHOWNORMAL "" "PROJECT com dados de exemplo"
  CreateShortCut "$SMPROGRAMS\PROJECT\Desinstalar o PROJECT.lnk" "$INSTDIR\Desinstalar.exe"

  ; desinstalador e registro em "Aplicativos instalados"
  WriteUninstaller "$INSTDIR\Desinstalar.exe"
  WriteRegStr HKCU "Software\PROJECT" "Pasta" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "PROJECT"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSAO}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${EMPRESA}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\PROJECT.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Desinstalar.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1

  ; janela própria precisa do WebView2 (já vem no Windows 11 e na maioria dos Windows 10)
  ReadRegStr $1 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  ReadRegStr $2 HKCU "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  ${If} $1 == ""
  ${AndIf} $2 == ""
    DetailPrint "Aviso: WebView2 não encontrado; o PROJECT abrirá pelo Microsoft Edge em modo aplicativo."
  ${EndIf}
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  InitPluginsDir
  File "/oname=$PLUGINSDIR\fechar-project.ps1" "${__FILEDIR__}/fechar-project.ps1"
  nsExec::Exec 'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "$PLUGINSDIR\fechar-project.ps1" -Pasta "$INSTDIR"'
  Pop $0
  Sleep 600
  Delete "$DESKTOP\PROJECT.lnk"
  RMDir /r "$SMPROGRAMS\PROJECT"
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\lib"
  RMDir /r "$INSTDIR\pagina"
  Delete "$INSTDIR\PROJECT.pyw"
  Delete "$INSTDIR\project.py"
  Delete "$INSTDIR\painel.py"
  Delete "$INSTDIR\PROJECT.ico"
  Delete "$INSTDIR\LEIA-ME.txt"
  Delete "$INSTDIR\config.exemplo.ini"
  Delete "$INSTDIR\project-erros.log"
  RMDir /r "$INSTDIR\__pycache__"
  MessageBox MB_YESNO|MB_ICONQUESTION "Apagar também a sua configuração do Odoo (incluindo a chave de API), anotações, pacotes e ajustes de jornada?$\r$\n$\r$\nEscolha Não se pretende instalar o PROJECT de novo." /SD IDNO IDNO manter
    RMDir /r "$INSTDIR"
    RMDir /r "$LOCALAPPDATA\PROJECT"
  manter:
  Delete "$INSTDIR\Desinstalar.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\PROJECT"
SectionEnd
