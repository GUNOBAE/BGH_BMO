# BMO 감정 이미지 · 승인 R10 렌더

이 폴더의 얼굴 이미지는 **승인된 R10 HTML을 Chromium에서 그대로 실행한 결과**다. 얼굴을 새로 그리거나 이미지 생성 모델로 재해석하지 않았다. 원본 SVG의 도형·색·눈물·시선·입 작화를 사용하며, 개별 PNG와 GIF의 화면 크기는 **800×480**이다.

> **무음 시각 예시:** 시간·활동·입 입력은 문서용으로 지정했다. 실제 대화나 노래를 녹화한 자료가 아니며, Raspberry Pi 화면·마이크·스피커·API·팔의 실기 검수 결과를 뜻하지 않는다.

## 여섯 가지 감정

![승인 R10의 기본, 기쁨, 슬픔, 놀람, 화남, 울음](emotions-overview.png)

| 감정 | 이미지 | 캡처 상태 |
|---|---|---|
| 기본 `neutral` | [neutral.png](neutral.png) | 대기·눈 뜸 |
| 기쁨 `happy` | [happy.png](happy.png) | 대기·눈 뜸 |
| 슬픔 `sad` | [sad.png](sad.png) | 대기·눈 뜸 |
| 놀람 `surprised` | [surprised.png](surprised.png) | R10의 작은 O 입을 유지하는 대기 상태 |
| 화남 `angry` | [angry.png](angry.png) | 원본 눈썹 연출이 자리 잡은 대기 상태 |
| 울음 `crying` | [crying.png](crying.png) | 원본 삼각형 눈물이 흐르는 대기 상태 |

`emotions-overview.png`는 위 6개 PNG를 같은 비율로 축소하고 이미지 바깥에 이름만 붙인 모음이다. 각 감정의 원본 크기와 위치를 따로 조정하지 않았다.

## 감정을 유지하는 대화 상태

| 예시 | 이미지 | 확인할 부분 |
|---|---|---|
| 기쁜 상태에서 듣기 | [listening.png](listening.png) | 기쁜 눈을 유지하며 오른쪽 위 시선·끄덕임 |
| 기쁜 상태에서 생각 | [thinking.png](thinking.png) | 기쁜 눈을 유지하며 왼쪽 위 시선·흠… 입 |
| 기쁜 상태에서 말하기 | [speaking.png](speaking.png) | 같은 기쁨 감정에 원본 열린 입 적용 |
| 울면서 듣기 | [crying-listening.png](crying-listening.png) | 울음 감정과 눈물 유지 |
| 울면서 생각 | [crying-thinking.png](crying-thinking.png) | 울음 감정·눈물과 생각 입의 결합 |

말하기 PNG는 `setSpeaking(true)`와 원본에서 지원하는 `setMouth('open', .25)` 호출로 표시했다. 나머지 정지 이미지는 원본 `BMOFace.inspect()`를 사용한다. 대기 예시에는 입 모양을 강제로 지정하지 않아 놀람의 `rest`를 포함한 원래 동작을 보존했다.

## 움직임과 노래

| 파일 | 예시와 입력 |
|---|---|
| [surprise.gif](surprise.gif) | R10에 포함된 무음 말하기 시연의 입 입력에 따라 놀람 눈 크기가 함께 변함 |
| [crying-cycle.gif](crying-cycle.gif) | 울음 감정을 유지한 대기 → 듣기 → 생각 → 말하기 → 대기 예시. 상태 전환 시각은 문서용으로 지정 |
| [joyful.png](joyful.png) · [joyful.gif](joyful.gif) | TWO MOODS 06의 `joyful` 노래 표정 |
| [gentle.png](gentle.png) · [gentle.gif](gentle.gif) | TWO MOODS 06의 `gentle` 노래 표정 |

R10에는 별도 시간표로 반복되는 ‘놀람 진입’ 애니메이션이 없다. `surprise.gif`는 **실제 입 열림과 눈 크기의 연동**을 보여준다.

노래 예시는 저장소의 분석기·플래너·렌더러를 변경하지 않고 사용했다. 외부 음원 대신 결정적인 합성 에너지 배열을 입력했으며 소리는 재생하지 않았다. 음표도 기존 플래너와 렌더러가 만든다. 이 방식은 **소리의 에너지 변화에 맞춘 연출**이며 가사·음소 인식이나 실제 노래의 동기화 검수는 아니다.

## 출처와 재현

- 캡처일: **2026-11-27 KST**.
- 승인 얼굴: `BMO_Screen_v13_2_7inch_preview_v10.html`.
- 얼굴 SHA-256: `8c3ef98ba0e0645213c95295a24d7353fc2865b5ad9bc85390360c4ec9b78c82`.
- 노래 코드 기준: `GUNOBAE/BGH_BMO`의 `58258fb9c150ddba73513580ef4217da18850bca`.
- 원본 R10의 7인치 확대 설정·단색 배경을 유지했다. 캡처할 때 임시 페이지의 ‘화면 돌아가기’ 버튼만 숨겼다.
- private HTML은 저장소로 복사하지 않았다. 캡처 전후 원본 SHA가 동일하다.
- 파일별 조건·실제 renderer 상태·크기·해시는 [manifest.json](manifest.json)에 있다.

재현 스크립트는 [render_emotion_gallery.py](../../tools/render_emotion_gallery.py)다. Pillow·Playwright와 사용 가능한 Chromium 실행파일, 위 SHA의 private R10, 해당 커밋의 코드 checkout이 필요하다.

```bash
python3 docs/tools/render_emotion_gallery.py \
  --face "/path/to/private/BMO_Screen_v13_2_7inch_preview_v10.html" \
  --candidate-root "/path/to/BGH_BMO-at-58258fb" \
  --chromium "/path/to/chromium"
```

스크립트는 입력 파일의 SHA를 먼저 검사한다. 문서 이미지 이외의 프로젝트 파일·private 얼굴·장치 설정을 수정하지 않는다.
