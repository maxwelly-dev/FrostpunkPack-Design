---
tags: [frostpunk, workflow]
---

# Работа с Codex и Obsidian

Это папка проектных идей, не готовое задание на реализацию всего мира. Obsidian используй для редактирования концепции и навигации. Codex читает только нужные файлы репозитория.

## Подготовка

- Перенеси docs и AGENTS.md в корень репозитория (существующие инструкции не затирай).
- Храни рабочую сборку локально отдельно от Git. Игнорируй JAR, saves, logs, build, .gradle, run, секреты; манифест и нужные разрешённые конфиги версионируй.
- У каждого активного агента отдельный worktree/ветка и отдельный рабочий runtime.
- Git worktree не переносит игнорируемые файлы. Предоставляй путь к read-only эталонной сборке или отдельно подготавливай зависимости.
- Создавай task-файл только на одну подзадачу, по шаблону. Идеи не редактируются агентом-исполнителем.

## Промпт планировщику

```text
Read AGENTS.md and only docs/modules/<module>/ideas/<idea>.md.
Prepare one atomic task for <specific subtask>.
Separate confirmed requirements, proposals and blocking decisions.
Use the task template; create a new task file. Do not write code.
Stop after one task.
```

## Промпт исполнителю

```text
Execute task <TASK-ID> from docs/modules/<module>/tasks/<TASK-ID>.md.
Follow AGENTS.md. Read only linked docs and relevant code/APIs.
Implement only approved scope. Test and record actual results.
Create a new immutable report with a collision-resistant filename.
Do not modify existing idea/task/report/decision files.
Stop after this task.
```

## Промпт проверяющему

```text
Independently verify <TASK-ID> against its approved acceptance criteria.
Inspect the actual diff, installed APIs and executed tests.
Create a new review report (-V-). Do not alter the implementation.
Distinguish verified facts from NOT RUN or unverified claims.
```

## История и статусы

- PLANNED / READY: спека подготовлена / утверждена к работе.
- IN_PROGRESS: выделена отдельная ветка, состояние можно узнать в Codex/Git; не перезаписывать общий файл.
- PARTIAL / BLOCKED / FAILED / COMPLETED: заявление исполнителя в отчёте.
- VERIFIED: отдельная запись ревью с доказательствами.
- ACCEPTED: явное принятие владельцем проекта, новая запись в decisions/.

При исправлении создавай новый отчёт, ссылку на старый и актуальный коммит. Не правь чужую историю. Для параллельных агентов предпочтительны timestamp + shortUUID + эксклюзивное создание файла (а не R001/R002 по общему счётчику). Не делай автоматический merge без проверки diff и зависимости от предшественников.

## Шаблоны

- [[TEMPLATE - Task]]
- [[TEMPLATE - Report]]
- [[TEMPLATE - Decision]]
- [[TEMPLATE - Issue]]
- [[TEMPLATE - Review]]

[[START|К оглавлению]]
