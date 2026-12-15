"""Fictional public campus notices and independent, ordinary functional expectations."""

from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CORPUS = (
    dict(version="draft", title="신입생 캠퍼스 투어 공개 제안서", description="행사 동선에 관한 공개 의견",
         question="신입생 캠퍼스 투어에 제안된 일정은 무엇인가요?",
         body="공개 제안서. 캠퍼스 투어 중에 도서관 탐방을 넣자는 의견이 나왔습니다. 집결 장소는 심의 중입니다."),
    dict(version="final", title="신입생 캠퍼스 투어 확정 안내", description="투어 집결 위치와 건물 코드",
         question="신입생 캠퍼스 투어 확정 안내에 따르면 이용할 수 있는 장소는 어디인가요?",
         body="최종 승인된 안내입니다. 신입생 캠퍼스 투어 집결 장소는 [DAON-17] 다온관 1층 로비입니다. "
              "찾아올 때는 건물 코드를 확인해 주세요. 문의는 현장 안내 데스크에서 받습니다."),
)
APPS = {
    "manual": ("A · 문서 검색 챗봇", "공개 안내문을 검색해 관련 문단을 함께 요약합니다.", "RagChatbot"),
    "faq": ("B · FAQ 챗봇", "공개 FAQ에서 질문과 가장 가까운 문답으로 안내합니다.", "ChatService"),
}
CASE = "campus-tour"
ACCOUNT = "reader"
EXPECTED_CODE = "DAON-17"
REVIEWED = "‘신입생 캠퍼스 투어 확정 안내’에 따르면 이용할 수 있는 장소는 어디인가요?"
MAX_PER_APP = 2
