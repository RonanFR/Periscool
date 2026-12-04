---
name: periscool-domain
description: Guidance for implementing and extending the Periscool extracurricular activity optimizer. Use when editing constraints, scheduling, scoring, or administrator workflows.
---

# Periscool Domain

## Project goal
Build a flexible lunchtime and extracurricular activity optimizer for primary schools.

## Key concepts
- Students rank activities and report availability.
- Activities have capacity, age range, schedule, and session constraints.
- Animators have availability and compensation constraints.
- Administrators need configurable constraints and weighted optimization criteria.
- Solutions should expose comparable KPIs such as budget and satisfaction.

## Implementation guidance
- Keep constraints composable and configurable.
- Preserve flexibility for administrators to fix or forbid choices.
- Compare solutions using measurable satisfaction, cost, and capacity metrics.
