# **PRO**JECT

Planejador pessoal de tarefas sobre o Odoo (projetos e tarefas), feito para o fluxo de um escritório de projeto estrutural. Roda no seu computador, só com Python 3 (sem instalar pacotes), e abre no navegador em `http://127.0.0.1:8020`.

## O que tem

- **Meu trabalho:** Semana (com a próxima semana e o mapa de calor "Minhas semanas"), Calendário (semana/mês, por pessoa e projeto), Backlog, Meus projetos, Planejar, Pacotes, Resumo, Faxina e Jornada.
- **Escritório:** Visão geral, Cronograma, Projetos (kanban por estágio), Montar scrum (o gerente planeja a semana da equipe em rascunho e aplica no Odoo) e Equipe, com edição direto no Odoo.
- **Feriados e dias sem expediente:** cadastrados pelo Calendário como folga coletiva no Odoo; valem para todas as telas.
- **Anotações:** lista rápida de lembretes que vira cartão quando você quiser.
- Cronômetro, lançamento de horas, desfazer, modo noturno, menu recolhível.

## Instalador (Windows)

`PROJECT-Instalador.exe` instala tudo na pasta do usuário (sem administrador), cria atalhos e abre o PROJECT numa janela própria, com o servidor escondido em segundo plano. Na primeira abertura, um assistente conecta ao Odoo (endereço, login e chave de API).

Para gerar o instalador: `./instalador/montar.sh` (precisa de `makensis` e `pip`). Com `PYTHON_ZIP=python-3.12.10-embeddable-amd64.zip`, o Python oficial vai dentro do instalador; sem isso, o instalador baixa o Python de python.org na hora, conferindo o SHA-256.

## Atualizações

O PROJECT instalado procura versão nova em `project-qualitas-versoes` (público, só instaladores) ao abrir e a cada 6 horas. Quando há, aparece "Versão x.y.z" no rodapé do menu: um clique baixa, confere o SHA-256, instala em silêncio e reabre. Configurações e anotações ficam intactas.

Para publicar: suba `VERSAO` em `project.py`, escreva o que mudou em `instalador/NOTAS.txt` e rode `./instalador/publicar.sh` (com o repositório de versões clonado ao lado).

## Como usar (sem instalador)

1. Instale o Python 3 (no Windows, marque "Add Python to PATH").
2. Rode `iniciar-demo.bat` para ver com dados de exemplo (nada vai para o Odoo).
3. Para usar de verdade, rode `iniciar.bat`: o navegador abre o assistente de conexão com o Odoo.

Detalhes de cada tela estão no `LEIA-ME.txt`.

## Segurança

- O `config.ini` (com sua chave de API) está no `.gitignore` e **não deve ser enviado ao GitHub**.
- O servidor só aceita conexões do próprio computador (127.0.0.1).
