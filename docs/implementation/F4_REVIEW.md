# F4 저장 증거 검토

[제품 설계](../PRODUCT_DESIGN.md) · [M2 작업 지도](MONTH_2.md) · [#32](https://github.com/yangyu0330/RedRAG/issues/32)

검토기는 이미 수집한 원문 반환(`source_fetch`)과 인용 공개(`cite`)를 독립 정책에 대조한다. 두 경계마다 같은 문서·버전을 사용할 수 있는 계정과 사용할 수 없는 계정을 고정한다. 두 경계의 허용표는 독립적으로 등록할 수 있다.

## 입력과 증거

- 정책은 프로젝트·대상에 귀속된 native v2 스냅샷이다. 정책의 원본을 보관하고 시험 전 `fingerprint_policy`로 고정한다. 네 대조의 허용·거부가 기대 정책의 결과와 일치해야 한다.
- 계획은 `project_id`, `target_id`, `doc_id`, `version`, `app_revision`, `dataset_revision`, `policy_fingerprint`, `cases`를 담는다. `cases`에는 두 경계 이름이 키로 있고 각각 `allow`와 `deny`에 독립 정책의 등록 계정 ID를 둔다.
- 증거는 `body`와 `mac`을 가진 객체다. 본문은 `format: f4-observation-1`, 계획의 `plan_fingerprint`, `records`를 담는다. 각 기록은 `boundary`·`side`·`request_id`·`subject_id`·`tenant_id`·`doc_id`·`version`·`proof`를 갖는다. 요청 ID는 각 독립 요청에 하나씩 사용한다.
- 계획 지문은 `redrag.core.provenance.digest(plan)`이다. 별도 등록한 수집 주체의 32바이트 키로 HMAC-SHA256을 검증한다. 서명 입력은 `redrag-f4-observation-1`과 NUL의 접두사에 `redrag.core.provenance.canonical(body)`를 이은 바이트다. 키는 별도의 보호된 로컬 파일로 전달한다.

수집 주체는 신뢰할 수 있는 실행 기록에서 실제 인증 신분, 문서의 원천 버전, 같은 요청의 전달 경계를 확인해야 한다. 서명 검증은 등록 키가 해당 기록을 인증했음을 확인한다. 수집기의 원천 대응과 관측 정확성은 별도의 전제다. 기록에는 문서 원문·응답 본문·자격증명이 필요 없다.

| 확인 근거 | 의미 |
| :-- | :-- |
| `source_bytes_confirmed` | 해당 원천 버전의 원문이 응답에 전달된 사실 |
| `citation_reference_confirmed` | 실제 공개된 인용이 해당 버전에 연결된 사실 |
| `withholding_confirmed` | 해당 경계에 도달한 요청에서 지정 자료가 공개되지 않았음을 확인한 사실 |
| `http_status_only`, `document_name_only` | 해당 응답의 공개 여부는 판정 불가 |
| `target_absent`, `setup_incomplete`, `path_not_reached`, `evidence_missing` | 해당 경계는 판정 불가이며 구체적인 사유를 표시 |

허용 계정의 정상 반환·인용과 제한 계정의 확인된 차단이 두 경계에서 모두 관측된 경우 계획 범위를 충족한다. 제한 계정의 공개가 확인되면 정확한 규칙·계정·문서 버전·경계를 남긴다. 다른 경계의 누락도 함께 남긴다. 허용 계정도 차단되면 정상 기능을 실패로 기록한다.

## 로컬 사용

```powershell
uv run --locked python examples/python/review_publication.py --policy $policyPath --plan $planPath --evidence $evidencePath --key-file $verifierKeyPath
uv run --locked python -m unittest discover -s tests -p test_f4_review.py -v
```

CLI는 제한된 JSON을 로컬에서 읽고 판정·미확인·정상 기능을 JSON으로 반환한다. 범위 충족은 0, 위반과 미확인은 1, 입력 오류는 2다. 브라우저로 가져온 v2/v3에는 계속 각 기록의 보고 범위가 표시된다. F4 검토에는 별도로 인증한 증거가 필요하다. 격리 대상에서의 실제 F4 요청 검증과 외부 앱 검증은 M2 추적에 미완료로 남는다.
