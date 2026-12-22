# Experiments

Replica의 모델 선정, 프롬프트·검색(RAG)·말높임 같은 개인화 단계 실험과 AI 서버 지연 시간 측정을 관리합니다.

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`results/`](results/) | 날짜·이슈별 실험 결과 문서 |
| [`baseline/`](baseline/README.md) | 현 LLM baseline 평가(#33) |
| [`evaluation/`](evaluation/README.md) | 평가 지표·모델 비교 프로필(#36·#37) |
| [`model77/`](model77/README.md) | 서비스 모델 재비교 도구(#77) |
| [`rag/`](rag/README.md) | 오프라인 RAG 검색·생성 실험(#59) |
| [`warmup_timing/`](warmup_timing/README.md) | 워밍업·구간별 지연 측정(#96) |

## 빠르게 실행·확인

저장소 루트에서 실행하는 실험 도구 테스트입니다. 평가 실행·채점 방법은 각 도구의 README를 따릅니다.

```bash
python -m unittest discover -s experiments/baseline/tests -v
python -m unittest discover -s experiments/evaluation/tests -v
python3 -m unittest discover -s experiments/model77 -p 'test_*.py' -v
```

## 문서 안내

- [결과 문서 목록](#결과-문서-목록)
- [실험 도구 안내](#실험-도구-안내)
- [현 LLM baseline 평가 (#33)](#현-llm-baseline-평가-33)
- [평가 지표 확장 (#36)](#평가-지표-확장-36)
- [화자 귀속 단일 변경(O3) DEV 실험 (#100)](#화자-귀속-단일-변경o3-dev-실험-100)
- [서버 워밍업·구간별 지연 (#96)](#서버-워밍업구간별-지연-96)
- [병합본 `main` 개인화 전체 흐름·질의 인코더 재검증 (#171)](#병합본-main-개인화-전체-흐름질의-인코더-재검증-171)
- 서비스 AI 코드: [`ai/README.md`](../ai/README.md)

---

- `configs/`: 평가 실행 설정
- `results/`: 공유 가능한 지표, 표, 분석 결과

결과에는 실행 날짜, 코드 커밋, 모델·설정, 평가 데이터 버전·출처, 측정 방법을 함께 기록합니다.
개인 발화·대화·전사문·생성 응답 등 민감한 원문은 결과 파일에도 넣지 않습니다.
가중치·체크포인트·대용량 산출물은 Git 밖에서 관리하고 준비 방법만 문서화합니다.

## 결과 문서 목록

| 날짜 | 이슈 | 주제 | 결과 |
| --- | --- | --- | --- |
| 2026-10-10 | #33 | Qwen2.5-7B-Instruct baseline 평가 | [결과](results/2026-10-10-qwen2.5-7b-baseline/README.md) |
| 2026-10-13 | #36 | Qwen2.5-7B-Instruct 평가 지표 확장 | [결과](results/2026-10-13-qwen2.5-7b-evaluation/README.md) |
| 2026-10-17 | #37 | 기본 모델 비교 평가 | [결과](results/2026-10-17-issue37-model-comparison/README.md) |
| 2026-10-22 | #55 | 근거성 개선 시스템 프롬프트 실험 | [결과](results/2026-10-22-issue55-prompt-experiment/README.md) |
| 2026-10-25 | #58 | 근거성 보완과 말투 프로필 적용 프롬프트 2차 실험 | [결과](results/2026-10-25-issue58-prompt-round2/README.md) |
| 2026-10-30 | #59 | 오프라인 RAG 실험 | [결과](results/2026-10-30-issue59-rag-offline/README.md) |
| 2026-11-05 | #77 | 서비스 모델 재비교(3개 라운드). 교체 후보 없이 `Qwen/Qwen3-8B` 기준선 유지 | [결과](results/2026-11-05-issue77-model-recomparison/README.md) |
| 2026-11-07 | #77 후속 | Qwen3.5-9B DEV 비교 | [결과](results/2026-11-07-qwen35-9b-dev/README.md) |
| 2026-11-07 | #88 | 말높임 LoRA DEV1·DEV2·DEV3 실험 | [결과](results/2026-11-07-issue88-register-lora/README.md) |
| 2026-11-09 | #95 | 근거성·말투 오류 원인 분리 DEV 실험 | [결과](results/2026-11-09-issue95-error-source-split/README.md) |
| 2026-11-10 | #100 | 화자 귀속 단일 변경(O3) DEV 실험 | [결과](results/2026-11-10-issue100-speaker-attribution/README.md) |
| 2026-11-14 | #96 | 준비 완료 전 워밍업·구간별 지연 측정 | [결과](results/2026-11-14-issue96-warmup-timing/README.md) |
| 2026-12-04 | #96 | AI 서버 단독 생성 지연 측정 | [결과](results/2026-12-04-issue96-generation-latency/README.md) |
| 2026-12-11 | #171 | 병합본 `main` 개인화 전체 흐름·질의 인코더 재검증 | [결과](results/2026-12-11-issue171-main-personalization-flow/README.md) |

서비스 답변 모델은 `Qwen/Qwen3-8B`입니다(2026-11-10 PM 결정, #107. [`backend/README.md`](../backend/README.md) 환경변수 `LLM_MODEL_NAME` 참조). 비교 근거는 위 #37·#77 결과입니다.

## 실험 도구 안내

- [baseline/](baseline/README.md): 현 LLM baseline 평가(#33)
- [evaluation/](evaluation/README.md): 평가 지표·모델 비교 프로필(#36·#37)
- [rag/](rag/README.md): 오프라인 RAG 검색·생성 실험(#59)
- [model77/](model77/README.md): 서비스 모델 재비교 도구(#77)
- [lora88/](lora88/README.md): 말높임 LoRA 실험(#88)
- [persona_guard/](persona_guard/README.md): 페르소나 가드 실험·런타임 유틸리티
- [stage1-95/](stage1-95/README.md): 오류 원인 분리 오프라인 도구(#95)
- [stage1-100/](stage1-100/README.md): 화자 귀속 DEV 도구(#100)
- [warmup_timing/](warmup_timing/README.md): 워밍업·구간별 지연 측정(#96)

## 현 LLM baseline 평가 (#33)

실행·채점 안내: [baseline/README.md](baseline/README.md).
확정한 합성 질문 20개로 현재 모델의 기준값을 먼저 측정합니다.
실제 개인 자료를 입력하지 않습니다. 합성 질문에서 생성한 답변도 공개 전에 개인정보와 민감한 내용을 확인합니다.

첫 실측 결과: [2026-10-10 Qwen2.5-7B-Instruct 평가](results/2026-10-10-qwen2.5-7b-baseline/README.md).
학교 GPU 본 평가 60회와 사용자 채점 20문항을 완료했으며, 사용자 점수와 보조 분석을 구분해 기록했습니다.

## 평가 지표 확장 (#36)

실행·채점 안내: [evaluation/README.md](evaluation/README.md).
사람의 의미 판단, JSON QA·지시 준수의 기계 채점, KoBEST와 운영 지표를 구분합니다.
확정한 합성 문항을 사용하며 기존 #33 결과를 보존합니다.
실측 결과: [2026-10-13 Qwen2.5-7B-Instruct 평가](results/2026-10-13-qwen2.5-7b-evaluation/README.md).
학교 GPU 생성 180회와 KoBEST 4,561문항을 완료했습니다. 사용자 전체 점수, AI가 작성하고 사용자 결정을 반영한 의미 판정, 기계 점수를 별도로 기록했습니다.

## 화자 귀속 단일 변경(O3) DEV 실험 (#100)

실측 결과: [2026-11-10 화자 귀속(O3) DEV 실험 결과](results/2026-11-10-issue100-speaker-attribution/README.md).
동결 기준·코드·합성 데이터: [experiments/stage1-100/README.md](stage1-100/README.md).
합성 `DEV-v3` 1,320문항(3,960응답)에서 기준선(`B`), `O3` 단일 변경(`A`), 정답 페르소나 진단군(`C`)을 비교했습니다. 주 지표는 통과했으나 근거성·핵심 사실 정답·안전한 답 보류 비열등성을 통과하지 못해 서비스 채택 승인이 없고(2026-11-25 담당자 미채택 확정), 별도 1회 후속 확인(`confirm-v3`)은 채점 중단으로 미결론으로 기록했습니다.

## 서버 워밍업·구간별 지연 (#96)

실행·분석 안내: [warmup_timing/README.md](warmup_timing/README.md).
준비 완료 전 합성 워밍업 동작, 워밍업 전후 첫 요청 지연, 구간별 처리 시간과 TTFT, 동시 요청 1/2/4건 응답 지연을 측정합니다.
실제 개인 발화나 대화 원문은 사용하지 않으며 합성 요청만 기록합니다.
실측 결과: [2026-11-14 Qwen3-8B 워밍업·구간별 지연 측정](results/2026-11-14-issue96-warmup-timing/README.md).
학교 GPU 작업 55389·55817에서 각 851건 요청을 완료했으며, 워밍업 전후 비교, TTFT, 구간별 시간, 동시성별 성공 지연과 미측정 범위를 함께 기록했습니다.
실측 결과: [2026-12-04 Qwen3-8B 생성 지연 측정](results/2026-12-04-issue96-generation-latency/README.md).

## 병합본 `main` 개인화 전체 흐름·질의 인코더 재검증 (#171)

실측 결과: [2026-12-11 병합본 `main` 개인화 전체 흐름·질의 인코더 재검증](results/2026-12-11-issue171-main-personalization-flow/README.md).
병합본 `main` 커밋 `7c70c99`에서 새 합성 기록 1건으로 기록 확정부터 앱의 인용 근거 표시까지 이어서 확인했습니다. 로컬 개발 환경 기준이며 앱 인용 표시는 사용자 수동 확인이고, 질의 인코더는 간접 확인과 이전 결과 인용입니다.
