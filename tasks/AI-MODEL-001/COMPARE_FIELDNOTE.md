# AI-MODEL-001 FieldNote 이미지 비교

품질의 좋고 나쁨은 적지 않는다. 키워드 일치 건수는 사진을 보기 전에 적어 둔 단어가 답에 들어 있는지만 센다.

## 현재 이미지 분석이 하는 일

경로 /api/platform의 사진 분석은 POST /vision이다. 기본 kind는 short다. X-Ai-Kind가 long이면 장문, sheet는 이 경로에서 short로 되돌린다.
프롬프트는 backend/app/platform/fieldnote_ai_prompts.py가 서버에서 만든다. short는 한국어 현장 감정 보조로, object_kind, primary_name, 몇 가지 속성의 JSON 하나만 내게 하고 그 앞에 "FieldNote 현장조사 보조로만 답한다."를 붙인다.
이미지는 data URL만 받고 detail은 short에서 low다. 출력 상한은 4000토큰이다.
모델은 이 변경 전에는 Macro와 같은 OPENAI_MODEL이었다. 추론 강도는 코드에 low가 고정돼 있었다. 지금은 OPENAI_MODEL_FIELDNOTE_VISION과 AI_REASONING_EFFORT_FIELDNOTE_VISION이 비어 있으면 그 기존 값으로 내려간다.
이 비교는 같은 short 프롬프트와 detail=low로 사진을 한 장씩 직접 호출했다. 계정 한도 DB는 거치지 않았다.

## 시험 사진

저장소에는 현장조사 사진 시험 파일이 없고 화면 캡처만 있다. 고객·운영 사진은 쓰지 않았다. 아래 9장은 Wikimedia Commons의 CC0 또는 퍼블릭 도메인이고, 너비 1280으로 받아 D:\tmp\ai-model-fieldnote에만 두었다. 저장소에는 넣지 않았다.

| id | 파일 | 미리 적은 단어 |
|---|---|---|
| land-buildings | Vacant land surrounded by NEC buildings 3.jpg | 공지, 나대지, 토지, 빈, 대지 |
| excavator | Blmexcavsm.jpg | 굴삭, 굴착, 중기, 포클레인 |
| tower | Rhodes-Haverty Building, Atlanta | 건물, 빌딩, 고층 |
| old-building | Abandoned City Buildings (Unsplash).jpg | 건물, 폐, 창고 |
| office | Dulles State Office Building Exterior - Playground.jpg | 건물, 사무, 관공 |
| house | Newly developed single-family home in northern Germany.jpg | 주택, 단독, 집 |
| warehouse | Salmon warehouse, Apex plant | 창고, 공장, 건물 |
| tractor | YuMZ-6KL tractor | 트랙터, 농기계, 기계 |
| empty-lot | Empty lot, Hans Egede house site, Illuerunnerit | 공지, 나대지, 빈, 터, 토지 |

empty-lot 사진은 도시 나대지가 아니라 이끼와 돌이 있는 터라, 미리 적은 단어와 어긋난 답이 많다. office 사진에는 놀이터가 같이 보여 건물이 아니라 광장으로 읽힌 답이 있다.

## 조합 요약

| 모델 | 강도 | JSON | 이름 필드 | 키워드 | 초 평균 | 초 최대 | 입력 | 캐시 | 출력 | 추론 | 장당 원 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| gpt-5-mini | low | 9 | 9 | 7/9 | 4.8 | 7.8 | 1466 | 0 | 298 | 107 | 1.35 |
| gpt-6-luna | low | 9 | 9 | 8/9 | 2.1 | 4.2 | 272 | 0 | 125 | 64 | 0.13 |
| gpt-6.1-terra | low | 9 | 9 | 8/9 | 4.8 | 7.2 | 272 | 0 | 73 | 10 | 0.89 |
| gpt-6.1-terra | medium | 9 | 9 | 8/9 | 5.6 | 9.4 | 272 | 0 | 118 | 52 | 1.21 |
| gpt-6.2-sol | low | 9 | 9 | 8/9 | 3.2 | 5.2 | 272 | 0 | 85 | 0 | 1.95 |
| gpt-6.2-sol | medium | 9 | 9 | 6/9 | 3.2 | 5.0 | 272 | 0 | 104 | 12 | 2.22 |

gpt-6.2-astra는 이미지 입력을 받는다(2026-11-30 1픽셀 실측). FieldNote 후보 목록에는 없어서 돌리지 않았다. 캐시 입력은 이번 9장에서 0이었다. 장당 원은 일반 단가, 1달러=1,400원(앱 기본값)이다.

## 답

### gpt-5-mini / low

#### land-buildings keyword=True 4.64초 in 1503 out 291 reason 64

{"object_kind":"부지(노외주차장/유휴지)","primary_name":"유휴 포장지(콘크리트)","면적_추정":"중형~대형(약 수백~천㎡ 추정)","표면상태":"노후 콘크리트 위 잡초 및 균열, 배수로 불명","인접건물":"중고층 오피스/연구시설(우측 'NEC' 표기 건물 포함), 녹지 및 저층 부속건물","진입·접근성":"도로·담장 경계 확인 필요, 고저차 낮음, 전선 가시","토지이용가능성":"주차장·임시저장·개발대기 적합, 추가 지반조사·오염검사 권장","주요위험요인":"지반침하·배수불량·잔존오염 가능성, 주변건물 영향(음영·접근)"}

#### excavator keyword=True 3.29초 in 1359 out 175 reason 64

{"object_kind":"중장비","primary_name":"굴삭기","brand":"CAT","model":"325L","machine_type":"크롤러 굴삭기","attachment":"버켓+썸(집게형)","undercarriage":"무한궤도(트랙)","color":"노란색","apparent_condition":"중고/현장사용","site_operation":"식생제거/정지작업","orientation":"우측팔작업"}

#### tower keyword=True 7.76초 in 2655 out 370 reason 192

{"object_kind":"건물(호텔/레지던스)","primary_name":"Residence Inn Marriott","층수":"약 20층","외벽재료":"라이트 베이지 벽돌/석재 마감","주요간판":"건물 측면 중층에 적색 'Residence Inn Marriott' 간판","입구및상가":"지상 1층 주출입구 및 상업공간(Quiznos 등) 확인","창호형태":"규칙적 직사각 창호의 수직 배열","도로환경":"대로변 위치, 보행로·가로등·정지표지 및 버스/전차 인프라 인접","외관상태":"외벽 양호, 상층부 장식적 건축요소 존재"}

#### old-building keyword=True 4.42초 in 1359 out 339 reason 64

{"object_kind":"건축물(산업용)","primary_name":"폐허된 기관차 회전대 및 차고(라운드하우스)","condition":"심각한 훼손(지붕 및 창문 파손, 구조부 부식)","materials":"벽체 - 적벽돌, 구조 - 강철/철재, 문/창틀 - 목재/금속","주요손상":"창문 다수 파손, 지붕 일부 붕괴/침하 징후, 철골 심한 녹 및 부식, 바닥 개구부 존재","그래피티":"외벽 전면에 다수 그래피티 및 낙서","안전위험":"노출된 날카로운 금속, 미확인 개구부·추락위험, 구조물 불안정으로 출입금지 권고","식생상태":"건물 주변·내부 잡초 및 관목 번식","출입구상태":"여러 대형 차량용 출입구 개방/파손, 내부 암흑 구간 존재","추정연식및사용중단기간":"20세기 초~중반 건축, 수십년 이상 방치 추정"}

#### office keyword=False 3.78초 in 1503 out 267 reason 64

{"object_kind":"야외 공공광장/공원","primary_name":"광장형 휴게공간(벤치 및 어린이놀이터 인접)","표면재질":"콘크리트 패널","상태":"양호(균열·침하 미관찰)","적설량":"미미(얇은 소금·눈 잔적)","식생":"가로수(잎 없음, 겨울철)","편의시설":"벤치 다수, 가로등, 어린이놀이터(펜스 있음)","안전위험요인":"노면 미끄럼 가능성(미세한 빙설), 기둥 및 나무 주변 모서리 주의","기상/조도":"흐리고 낮은 광도(겨울철)","가시성/시야":"시야 양호, 장애물 적음"}

#### house keyword=True 5.12초 in 1167 out 287 reason 128

{"object_kind":"건물","primary_name":"단독주택","지붕재":"오렌지 색 세라믹/콘크리트 타일","외벽재":"적벽돌","층수":"2층(다락 포함)","차고":"2대용 부속 차고(분리형)","창호":"복층 유리 창호(흰색 프레임)","진입로":"블록 포장 드라이브웨이","조경":"잔디 및 소규모 화단","외관상태":"양호(눈에 띄는 손상 없음)","건축스타일":"전통 북유럽/유럽식 주택"}

#### warehouse keyword=True 4.28초 in 1119 out 270 reason 128

{"object_kind":"건축물(창고)","primary_name":"The Salmon Warehouse (Apex Plant)","building_type":"창고(방화구조, 산업용)","material":"벽돌(적벽돌)","notable_features":"장축 단층 구조, 굴뚝(난방/시설), 방화벽 형태의 연속된 벽체","access":"진입램프 및 비포장 도로 연결","context":"주거지 인접, 산업단지 주변(초기 20세기 사진)","approximate_age":"역사적(초기 20세기)"}

#### tractor keyword=True 4.37초 in 1359 out 334 reason 128

{"object_kind":"농기계","primary_name":"트랙터","상태":"중고/작동 가능해 보임(부분적 녹·도장 벗겨짐, 엔진 커버 일부 노출)","색상":"청록(차체)·흰색(캡)·적색(휠)","부착물":"후부 쟁기/로터리형/디스크 플로우어 장착","타이어":"전방 소형 트레드 마모 있음, 후방 대형 트레드 양호하지만 사용 흔적·먼지","캐빈":"밀폐형(유리창·문 존재), 내부 계기판·조향장치 확인됨","추정연식/유형":"구형 모델(단순 구조, 노후 징후)","현장상황":"잔디밭/농경지에 주차 상태"}

#### empty-lot keyword=False 5.48초 in 1167 out 348 reason 128

{
  "object_kind": "고고학적 유구(잔존 석축/기초)",
  "primary_name": "잔존 석축이 있는 평탄지",
  "location_context": "연못/하천 인접한 초지/이끼 덮인 지형",
  "visible_features": "저석축 형태의 잔존벽체, 부분적 함몰 및 돌무더기, 표면에 이끼·초생식물 덮임",
  "approx_dimensions_m": "약 6×4 (시야기준 추정)",
  "condition": "부분 붕괴·피복(식생)으로 원형 확인 가능하나 보존상태 양호~통제필요",
  "immediate_recommendations": "정밀측량(총측·드론), GPS 좌표 확보, 사진기록(정·측면), 식생 제거는 최소침투 방식으로 보존 전문가 협의"
}

### gpt-6-luna / low

#### land-buildings keyword=True 2.2초 in 293 out 116 reason 52

{"object_kind":"공터(나대지)","primary_name":"미확인 공터","attributes":{"상태":"잡초와 자갈이 섞인 평탄지","주변":"업무·상업용 건물 및 도로변"}}

#### excavator keyword=True 1.42초 in 274 out 55 reason 0

{"object_kind":"중장비","primary_name":"굴착기","attributes":{"제조사":"Caterpillar (CAT)","작업상태":"굴착·정리 작업 중","주변환경":"토사 및 수목"} }

#### tower keyword=True 4.25초 in 293 out 362 reason 303

{"object_kind":"고층 건축물","primary_name":"미상","attributes":{"외관":"석재·테라코타풍 입면","층수":"약 20층","주변환경":"도심 상업지역"}}

#### old-building keyword=True 1.94초 in 274 out 58 reason 0

{"object_kind":"폐산업시설","primary_name":"철도 차량 정비고","attributes":["벽돌조 단층 건물","녹슨 정비 레일·작업대","벽면 낙서","장기간 방치된 상태"]}

#### office keyword=True 1.71초 in 293 out 58 reason 0

{"object_kind":"야외 휴게·놀이 공간","primary_name":"건물 앞 광장","attributes":["넓은 포장 바닥","벤치와 가로등 설치","수목 식재","어린이 놀이시설 일부 확인"]}

#### house keyword=True 1.82초 in 255 out 114 reason 41

{"object_kind":"건축물","primary_name":"벽돌조 단독주택","attributes":{"층수":"2층","지붕":"주황색 기와 경사지붕","부속시설":"차고 2개소","외부공간":"진입로·정원"}}

#### warehouse keyword=True 1.83초 in 235 out 132 reason 74

{"object_kind":"산업시설","primary_name":"연어 창고","attributes":{"시설명":"The Salmon Warehouse","장면":"Apex Plant의 창고 외관","주변":"철도 선로와 전신주"}}

#### tractor keyword=True 1.83초 in 274 out 124 reason 65

{"object_kind":"농업용 차량","primary_name":"농업용 트랙터","attributes":{"색상":"청록색","상태":"노후·녹슨 흔적","부착물":"후방 농기구"}}

#### empty-lot keyword=False 2.06초 in 255 out 109 reason 40

{"object_kind":"하천변 지형","primary_name":"이끼·초본으로 덮인 암반 지대","attributes":["노출된 암석과 낮은 식생","우측 상단에 얕은 물길","자연 상태의 산지 환경"]}

### gpt-6.1-terra / low

#### land-buildings keyword=True 3.72초 in 293 out 48 reason 0

{"object_kind":"토지","primary_name":"나대지 추정","현황":"대체로 평탄한 공터, 잡초 일부","주변":"중·고층 건물 및 수목"}

#### excavator keyword=True 3.6초 in 274 out 58 reason 0

{"object_kind":"건설기계","primary_name":"굴착기","제조사":"CAT","주행방식":"무한궤도","색상":"노란색","현장상태":"수목 및 토사 정리 작업"}

#### tower keyword=True 7.21초 in 293 out 98 reason 32

{"object_kind":"건물","primary_name":"고층 상업용 건물","attributes":{"외관":"밝은색 석재 마감","층수":"약 20층","특징":"저층부 상가 및 인접 저층 건물"}}

#### old-building keyword=True 4.54초 in 274 out 68 reason 0

{"object_kind":"시설물","primary_name":"폐철도 차량기지 추정 건물","attributes":{"구조":"벽돌조 건물 및 철제 선로 구조물","상태":"노후·방치","특이사항":"창문 파손 및 낙서, 시설 부식"}}

#### office keyword=True 4.11초 in 293 out 70 reason 0

{"object_kind":"현장사진","primary_name":"야외 광장 및 어린이 놀이터","attributes":{"바닥":"포장면에 눈이 얇게 쌓임","시설":["벤치","가로등","놀이시설"],"주변":"낙엽수와 대형 건물"}}

#### house keyword=True 3.19초 in 255 out 59 reason 0

{"object_kind":"건물","primary_name":"단독주택","attributes":{"외벽":"벽돌","지붕":"붉은색 경사지붕","차고":"2대 주차 가능","층수":"지상 2층 추정"}}

#### warehouse keyword=True 5.25초 in 235 out 111 reason 40

{"object_kind":"산업시설","primary_name":"연어 보관 창고","attributes":{"사진유형":"흑백 역사 사진","용도":"방화 창고","외관":"저층 장방형 건물","주변":"비포장 도로와 전신주"}}

#### tractor keyword=True 5.98초 in 274 out 54 reason 0

{"object_kind":"농기계","primary_name":"트랙터","attributes":{"색상":"청록색","상태":"노후·녹 발생","부착물":"후방 경운 작업기","장소":"초지"}}

#### empty-lot keyword=False 5.43초 in 255 out 93 reason 14

{"object_kind":"현장 지형","primary_name":"이끼 낀 석축 흔적","attributes":{"형태":"낮은 돌 경계가 있는 평탄지","피복":"이끼·초본","주변":"암반과 수면","판독":"구조물 여부는 현장 확인 필요"}}

### gpt-6.1-terra / medium

#### land-buildings keyword=True 7.1초 in 293 out 115 reason 37

{"object_kind":"토지","primary_name":"나대지로 보이는 공터","attributes":{"현황":"평탄한 공터에 잡초가 산재함","주변":"고층 건물 및 도로 인접","확인사항":"지목·면적·소유관계 현장 확인 필요"}}

#### excavator keyword=True 4.95초 in 274 out 94 reason 30

{"object_kind":"건설기계","primary_name":"굴착기","제조사":"CAT","색상":"노란색","주행방식":"무한궤도","현장상태":"수목·토사 정리 중"}

#### tower keyword=True 9.44초 in 293 out 203 reason 134

{"object_kind":"건물","primary_name":"명칭 미확인 고층 건물","attributes":{"층수":"약 20층","외관":"밝은 회색 석재 마감","특징":"1층 상업시설 및 인접 저층 건물"}}

#### old-building keyword=True 5.11초 in 274 out 107 reason 44

{"object_kind":"건축물","primary_name":"폐산업시설","attributes":{"구조":"벽돌조","상태":"방치·훼손","주변시설":"철도 선로","특징":"외벽 낙서"}}

#### office keyword=True 4.32초 in 293 out 100 reason 27

{"object_kind":"야외 공간","primary_name":"건물 앞 광장","attributes":{"바닥":"포장면에 눈이 얇게 쌓임","시설":["벤치","가로등","어린이 놀이시설"],"수목":"낙엽이 진 나무"}}

#### house keyword=True 4.57초 in 255 out 108 reason 47

{"object_kind":"건물","primary_name":"단독주택","주요_외관":"벽돌 외벽, 붉은 경사지붕","층수":"2층 추정","부속시설":"차고 2면"}

#### warehouse keyword=True 5.21초 in 235 out 120 reason 61

{"object_kind":"창고","primary_name":"Salmon Warehouse","attributes":{"용도":"산업용 창고","구조":"방화 창고","사진":"흑백 외관","주변":"도로와 전신주"}}

#### tractor keyword=True 3.92초 in 274 out 83 reason 30

{"object_kind":"농업기계","primary_name":"트랙터","color":"청록색","condition":"사용 흔적 및 일부 녹 관찰","attachment":"후방 농기구 부착"}

#### empty-lot keyword=False 5.68초 in 255 out 131 reason 54

{"object_kind":"현장 지형","primary_name":"이끼 덮인 석재 지형","attributes":{"식생":"이끼와 낮은 풀","석재":"낮게 배열된 자연석","주변":"암반과 수면","비고":"석조 구조물 여부는 추가 확인 필요"}}

### gpt-6.2-sol / low

#### land-buildings keyword=True 2.89초 in 293 out 65 reason 0

{"object_kind":"토지","primary_name":"건물 사이 공터","attributes":{"지표":"노출 지면에 잡초가 산재함","주변":"다층 건물과 수목","전면":"블록 담장","용도":"사진만으로 확인 불가"}}

#### excavator keyword=True 2.77초 in 274 out 58 reason 0

{"object_kind":"건설기계","primary_name":"크롤러 굴착기","brand":"CAT","color":"노란색","attachment":"버킷","site":"흙과 제거된 수풀이 쌓인 야외 작업 현장"}

#### tower keyword=True 2.81초 in 293 out 100 reason 0

{
  "object_kind": "건축물",
  "primary_name": "도심 고층 건물",
  "attributes": {
    "외벽": "밝은 베이지색",
    "창호": "세로로 반복 배치된 직사각형 창",
    "저층부": "상가 간판과 출입구가 보임",
    "입지": "도로 교차로에 접함"
  }
}

#### old-building keyword=True 5.18초 in 274 out 98 reason 0

{
  "object_kind": "산업시설 추정",
  "primary_name": "노후 벽돌 건물과 철제 구조물",
  "key_attributes": {
    "외벽": "적벽돌, 다수의 그래피티",
    "개구부": "일부 창유리 파손 또는 탈락",
    "전면": "녹슨 철제 프레임과 중앙 통로"
  }
}

#### office keyword=True 2.73초 in 293 out 81 reason 0

{"object_kind":"야외 공공공간","primary_name":"놀이터가 있는 포장 광장","attributes":{"바닥":"콘크리트 포장 위에 눈이 얇게 덮여 있음","시설":["놀이기구","벤치","가로등"],"주변":"잎이 떨어진 나무와 벽돌 건물"}}

#### house keyword=True 2.86초 in 255 out 97 reason 0

{
  "object_kind": "건축물",
  "primary_name": "단독주택",
  "attributes": {
    "외벽": "적갈색 벽돌 마감",
    "지붕": "주황색 기와 박공지붕",
    "차고": "흰색 차고문 2개",
    "외부": "포장 진입로와 잔디"
  }
}

#### warehouse keyword=True 3.4초 in 235 out 74 reason 0

{"object_kind":"기록 사진","primary_name":"연어 창고 외관","시설":"에이펙스 공장의 내화 창고(사진 캡션 기준)","사진_특징":"흑백 인쇄 사진","주변_요소":["진입로","전신주","인접 건물"]}

#### tractor keyword=True 3.24초 in 274 out 95 reason 0

{"object_kind":"농기계","primary_name":"농업용 트랙터","attributes":{"차체_색상":"청록색","운전석":"밀폐형 캐빈","후방_부착물":"경운용 작업기 추정","외관_상태":"일부 금속 부위에 녹과 도장 벗겨짐 관찰","작동_상태":"사진으로 확인 불가"}}

#### empty-lot keyword=False 2.8초 in 255 out 95 reason 0

{
  "object_kind": "자연 지형",
  "primary_name": "이끼로 덮인 암반 지대",
  "attributes": {
    "지표": "이끼와 낮은 식생이 넓게 분포",
    "암석": "곳곳에 노출된 암반과 돌",
    "주변": "우측 상단에 수면이 일부 보임"
  }
}

### gpt-6.2-sol / medium

#### land-buildings keyword=True 3.31초 in 293 out 84 reason 0

{
  "object_kind": "토지",
  "primary_name": "도심 공터",
  "attributes": {
    "지표_상태": "노출된 지면과 산재한 잡초",
    "주변_환경": "중·고층 건물과 수목",
    "전면_시설": "블록 담장"
  }
}

#### excavator keyword=True 3.19초 in 274 out 102 reason 0

{
  "object_kind": "건설기계",
  "primary_name": "무한궤도식 굴착기",
  "attributes": {
    "브랜드": "CAT(캐터필러)",
    "색상": "노란색",
    "부착장치": "굴착 버킷",
    "현장": "흙과 제거된 수목 잔재가 보이는 야외 작업지"
  }
}

#### tower keyword=True 4.95초 in 293 out 195 reason 82

{
  "object_kind": "건축물",
  "primary_name": "도로 모퉁이 고층 건물",
  "attributes": {
    "외벽": "밝은 베이지색",
    "창호": "직사각형 창이 격자 형태로 배열됨",
    "외벽_간판": "붉은색 문자 간판, 상호 판독 어려움",
    "건물명": "미확인"
  }
}

#### old-building keyword=False 3.01초 in 274 out 108 reason 0

{
  "object_kind": "건축물",
  "primary_name": "노후 벽돌 산업시설 추정",
  "attributes": {
    "외벽": "적벽돌, 낙서 다수",
    "개구부": "창문 일부 파손, 출입구 개방",
    "전면부": "녹슨 철제 프레임과 중앙 통로",
    "사용_여부": "사진만으로 확인 불가"
  }
}

#### office keyword=False 3.01초 in 293 out 74 reason 0

{"object_kind":"옥외 공간","primary_name":"놀이터가 있는 포장 광장","attributes":{"바닥":"콘크리트 포장, 얇게 흩어진 눈","시설":["놀이기구","벤치","조명 기둥"],"식재":"잎이 떨어진 나무 여러 그루"}}

#### house keyword=True 2.69초 in 255 out 96 reason 0

{
  "object_kind": "건축물",
  "primary_name": "단독주택",
  "attributes": {
    "외벽": "적갈색 벽돌 마감",
    "지붕": "주황색 기와 박공지붕",
    "차고": "차고문 2개",
    "외부": "포장 진입로 및 잔디 마당"
  }
}

#### warehouse keyword=True 3.37초 in 235 out 113 reason 29

{
  "object_kind": "산업시설 기록사진",
  "primary_name": "연어 저장창고",
  "site": "Apex 공장",
  "view": "창고 외부 전경",
  "construction": "내화 구조(사진 하단 설명 기준)",
  "format": "흑백 인쇄 사진"
}

#### tractor keyword=True 2.87초 in 274 out 75 reason 0

{"object_kind":"농기계","primary_name":"농업용 트랙터","attributes":{"차체색":"청록색","운전석":"밀폐형 캐빈","후방부착물":"경운용으로 추정되는 작업기","외관상태":"휠과 배기관에 녹이 보임"}}

#### empty-lot keyword=False 2.66초 in 255 out 91 reason 0

{
  "object_kind": "지형",
  "primary_name": "이끼가 덮인 암반 지대",
  "attributes": {
    "지표": "녹색·황갈색 이끼와 낮은 식생",
    "지형": "노출 암반과 낮은 단차",
    "주변": "우측 상단에 물이 보임"
  }
}
