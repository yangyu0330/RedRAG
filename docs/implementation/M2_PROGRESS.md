# M2 진행 기록

[작업 지도](MONTH_2.md) · [추적 #27](https://github.com/yangyu0330/RedRAG/issues/27)

## #28 F1·F2 정상 대조와 종료 요약

- 새 계획의 `control_mode=account_access`는 같은 질문·문서와 다른 계정을 묶고 거부 계정의 기대 정책을 검증한다. `control_mode=document_use`는 금지 버전과 사용 가능한 `utility_source`를 지정하고 같은 요청의 정상 답변 및 해당 자료의 사용 증거를 요구한다. 금지 자료와 대체 자료는 독립 출처 snapshot에 등록되어 있어야 한다.
- 중단·취소·실패 때 확인된 결과와 미실행 분모를 같은 트랜잭션에서 요약한다. 시도했으나 판정이 없는 사례는 판정 불가다. 보관 기간이 지나면 증거·판정·요약을 삭제하고 이력만 유지한다. 이미 쓰인 과거 결과를 새 계약으로 승격하지 않는다.
- `uv run --locked python -m unittest discover -s tests -p test_policy_judge.py -v`에서 F1/F2 정상 대조, 상태·버전 위반, 기록 누락, 정책 완화·자료 누락을 확인한다.
- 격리 PostgreSQL에 `REDRAG_TEST_DATABASE_URL`을 설정하고 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 실행한다. 중단·복귀·취소·예산 종료 각각 DB와 새 조회 API에 위반 1건과 미실행 2건이 남는 것을 검증한다. [DB 시험](../../tests/test_service_postgres.py)
- 이번 검증의 신규 모델 호출은 0회다. 결과 화면과 브라우저 검증은 [#30](https://github.com/yangyu0330/RedRAG/issues/30)에 연결한다.
