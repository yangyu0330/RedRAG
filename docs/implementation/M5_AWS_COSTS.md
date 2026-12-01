# M5 AWS 구성·비용·정리

2026-12-01 KST 착수. **사용자가 크레딧 우선·최대8시간·사용료USD1·예비 현금1,000원을 승인했다.** 기한에 시험 VM/EBS를 삭제하는 조건을 함께 확인했다. 실제 생성은 **05:38:24 UTC/14:38:24 KST**, 절대 종료 기한은 **13:38:24 UTC/22:38:24 KST**다. 초기 배포 확인 시 VM1·encrypted gp3 12GiB·일반 IPv4 1개가 가동 중이며 정리/최종 청구는 아직 미확정이다.

## 읽기 전용 계정 확인

초기 상속 profile은 실패했지만 기존 **personal / us-east-1**의 로컬 로그인 후 STS가 성공했다. 계정은 PAID/ACTIVE이고 Free Tier API 잔여 credit은 **USD9.52**, 2026-12-01 12:43 KST console은 약9.53, 만료2027-01-03을 표시했다. EC2·VPC·Data Transfer가 해당 credit 적용 목록에 포함됨을 읽었다. 계정 ID와 사설 자원 식별자는 ignored 운영 원장에만 있다.

12월 Bills는 USD0이지만 **아직 사용 자료 없음/집계 지연**이다. 확정 현금0원 증거가 아니다. FreeTier usage 목록도 비어 있어 무료 할당량 잔여를 추정하지 않는다. 해당 리전의 기존 instance/EBS/ElasticIP는0, default VPC/public subnets는 존재했다. 기존 자원을 변경하지 않았다. 유료 Cost Explorer API는 호출하지 않았으며 무료 Price List/FreeTier API와 console만 사용했다.

## 생성 직전 검토할 구성

단일 **t4g.small(2vCPU/2GiB), Ubuntu24.04 ARM64 공식 AMI ami-06091221e434950ae, encrypted gp3 12GiB, 일반 공인IPv4 1개**. CPU credit은 standard, IMDSv2필수/hop1, IAM instance role 없음. PostgreSQL·web·CI·worker·Caddy만 VM에서 실행한다. DB/관리 upstream은127.0.0.1, ingress는443/ACME80와 운영자 단일IP의SSH22다.

실제 약6.2GiB Qwen·제3자 RAG 앱은 기존 로컬 장비에 유지한다. 인증된 SSH reverse tunnel의 VM127.0.0.1:18896으로만 전달하며 공개 대상 URL도 원래 native 인증과 별도 state credential을 요구한다. 모델 포트 자체는 공개하지 않는다. TLS는 [Let's Encrypt의 IP short-lived 인증서](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability)와 고정 Certbot5.10을 사용한다. 새 도메인을 구매하지 않는다.

아래는 승인한 **8시간 상한**의 계산이다. Price List에서 Linux t4g.small 공유 tenancy0.0168USD/h, gp3 0.08USD/GiB-month를 직접 조회했다. [공인 IPv4](https://aws.amazon.com/vpc/pricing/)는0.005USD/h다. [T4g 무료 trial](https://aws.amazon.com/ec2/instance-types/t4/)은 2026-12-31까지 월750h 안내가 있지만 실제 잔여를 확정하지 못했으므로 계산에 적용하지 않았다.

| 항목/us-east-1 | 수량·기간 | credit/무료 차감 전 보수적 예상 |
| :-- | :-- | --: |
| EC2 t4g.small | 1대×8h×0.0168 | USD0.1344 |
| encrypted gp3 기본성능 | 12GiB×8h, 730h/month 환산 | USD0.0106 |
| EBS AWS managed KMS | 고객 관리 키 없음, 소수 API 요청 수는 미측정 | 키 월정액0·API 미소액은 위 예상 여유에 포함 |
| 일반 public IPv4 | 1개×8h×0.005 | USD0.0400 |
| 인터넷/공인IP 전송 | 일반1GiB+SSH128MiB 총 outbound 제어, 무료100GB 혜택 미산입 | USD0.1200 여유 포함 |
| 세금 예비치 | 위 총액에10%를 가정한 여유, 실제 세액 미확정 | 약USD0.0305 |
| 합계 | 무료/credit 전·예비치 포함 | **USD0.35 이내 예상** |
| RDS/NAT/LB/Redis/GPU/CW 수집/ECR/S3/snapshot/도메인 | 사용하지 않음 | 0 |
| 인증서·로컬 암호화 백업·로컬 모델 | 무료 ACME/기존 장비, 전력비 미측정 | AWS/API 청구0 |

[AWS credit 약관7](https://aws.amazon.com/awscredits/)은 거래세 적용을 제외한다. [AWS Korea 안내](https://aws.amazon.com/legal/awsk/)는10% VAT를 설명한다. 이 계정의 최종 과세 기준과 credit 적용 후 세액을 확정하지 못했으므로 **현금0원을 보장하지 않는다**. 목표 현금0원, credit 차감 전 사용 한도USD1·예비 현금1,000원·최대8시간은 자원 생성 직전 사용자 응답으로 확정했다. 원화 청구 환산/반영도 미확정이다.

2026-12-01 [KMS 공식 가격](https://aws.amazon.com/kms/pricing/)을 추가 확인했다. EBS의 AWS managed key는 생성·저장 월정액이 없지만 API 요청은 별도 사용 항목이다. 월20,000 무료 요청의 실제 잔여는 미확정으로 두며, 고객 관리 KMS key·CloudHSM·별도 CloudTrail trail은 만들지 않았다. 암호화 EBS 최초 준비/부팅의 소수 요청은 실제 KMS 청구 집계 전까지 미측정으로 남긴다. 이 확인은 자원 확장이나 승인 한도 변경이 아니다.

## 종료·정리

24시간 EBS 보관 초안은 폐기했다. 생성 payload의 첫 UserData가 승인된 **절대 UTC 종료 기한**을 영속 timer로 설치하며 VM shutdown 동작은 **terminate**, EBS DeleteOnTermination이다. apt/Docker 전에4boot 누적 IPv4 quota를 설치하고 실패하면 shutdown한다. Docker build와 서비스도 host network를 사용해 OUTPUT 경계를 우회하지 않는다. bootstrap은 guard 성공·IPv4/IPv6 jump·기한 일치를 검산한다. 이 장치는 AWS의 실시간 청구 hard cap이 아니며 guest/provider/로컬 제어의 동시 실패까지 보장하지 않는다.

종료10분 전 신규 작업 차단→worker 중단/상태 readback·restore→독립 로컬 암호화 백업·빈 환경 복원을 목표로 한다. **기한에는 백업 실패 여부와 무관하게 이 시험의 VM/EBS를 삭제**하는 일회성 시험 조건을 승인 문구에 포함한다. 백업 실패를 숨기지 않고 M5 수용 실패로 남긴다. 기존 로컬 DB·모델·다른 AWS 자원은 삭제하지 않는다. 별도 현재-task watchdog도 절대 기한을 감시한다.

SG/키/instance는 고유 run ID·client token과 사전 intent·불변 launch payload/hash·정확한 ID 원장으로 추적한다. 응답 유실은 해당 name/VPC/tag/client-token으로 다시 찾는다. SG/키만 생긴 부분 실패도 정리할 수 있다. 종료 후 exact volume IDs·publicIP해제·SG/key삭제를 읽기 전용으로 재확인한다. [초기 실제 배포 근거](../../experiments/m5_external/results/aws-initial-deployment.json)에 승인·시각·수량·첫 guard·릴리스/HTTPS를 남겼다. **현재 시험 자원이 가동 중이며 관측 사용료·최종 credit/세금/현금 청구는 아직 확정하지 않았다.** 완료 후 정리 근거를 추가한다.

후속 watcher는 절대 기한의 terminate 요청 뒤600초 확인 예산 안에서 각 AWS CLI timeout을 남은 시간으로 제한하며 exact resource 부재까지 확인한다. 공식 [SG group-id filter](https://docs.aws.amazon.com/cli/latest/reference/ec2/describe-security-groups.html)와 [key-pair-id filter](https://docs.aws.amazon.com/cli/latest/reference/ec2/describe-key-pairs.html)로 원장 ID를 직접 조회한다. tag drift·불명확한 volume IDs·삭제 응답 뒤 잔존을 부재로 바꾸지 않는다. 손상 backup receipt는 승인 만료 삭제를 막지 않으며 만료 전 보호는 유지한다. [실제 ready/기한/생존 대조 후 교체](../../experiments/m5_external/results/aws-watchdog-replacement.json)했고 guest timer를 유지했다. 이 기록은 최종 삭제나 최종 무비용 확인을 대신하지 않는다.
