---
title: Python 공부 노트
date: 2026-02-20
tags: [python, 공부]
---
# Python 공부 노트

## 가상환경 (venv)
프로젝트마다 `python3 -m venv .venv`로 가상환경을 만든다.
pip install은 항상 가상환경 안에서 실행해서 시스템 Python을 더럽히지 않는다.

## List comprehension
`[x * 2 for x in numbers if x > 0]` 처럼 반복문과 조건을 한 줄로 쓸 수 있다.
너무 길어지면 일반 for 문이 더 읽기 쉽다.

## f-string
`f"{name}님 안녕하세요"` 형식으로 변수를 문자열에 넣는다. format()보다 빠르고 읽기 쉽다.
