---
id: COMPAT-IDEA-05
type: idea
module: compat
status: audit
priority: P0
tags:
  - frostpunk
  - design/compat
---

# Подвижные конструкции Sable

> [!info] Статус
> Требуется исследование; состояние модов и совместимость не подтверждены.

Источник: Переписка и исходный список модов. Приоритет предложен для планирования.

## Концепция

Sable и Aeronautics — фундамент физической интеграции. Список тестов по отдельным владельцам: свет (Sable Dynamic Lights, Photomancy), жидкости/ёмкости (Encased Fluid Pipes, Connected Fluid Vessel compat, Parallel Pipes), тепло (Cold Sweat and Aeronautics, burners), звук (Sound Physics: Aeronautics), вес/баланс (Weight, Weighted Copycats), collision/impact (Sable: True Impact), мебель, канаты/колёса, constraints, освещение, ragdolls/corpses и перемещение транспорта. Изучить существующие compatibility addons прежде Mixin. Разделить матрицу на малые воспроизводимые случаи, не считать совместимость гарантированной.

## Связи

- [[CORE-IDEA-01 - Аудит сборки|CORE-IDEA-01]]
- [[WG-IDEA-12 - Физика Sable и обратная конвертация|WG-IDEA-12]]

## Атомарные задачи для Codex

- Создать матрицу stationary → moving → save/load → disassembly.
- Один тест на конкретную систему; при сбое отдельный issue.
- COMPAT-02/06/08 и TH-10 делегируются соответствующим идеям.

## Критерии проверки / результат MVP

- Фактические тесты с точными версиями; не дублируются блоки, ресурсы, эффекты; ресурсы освобождаются.

## Открытые решения

- Какие экспериментальные physics addons конфликтуют? Что отключить вместо исправления?

[[START|К оглавлению]]
