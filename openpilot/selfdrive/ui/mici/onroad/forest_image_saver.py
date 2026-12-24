"""토토로풍 화면보호기 — 그림 파일 방식 (개인 포크 전용, OnroadFaceMode=2).

장면별 일러스트 JPG를 gui_app.texture로 불러 표시하고,
깜빡이는 우산 기울기+방향으로 흐르는 네온 가장자리로, eGPU·정지신호·네온 글자는 오버레이로 얹는다.
통통 뛰기는 텍스처 dst 위치 흔들기로 표현한다.
표지판은 평상시 장면에서 연한 파랑이고, 오토홀드 그림에서만
왼쪽 기둥 위 둥근 빨간 표지판 안에 버스 그림과 작은 AUTO HOLD 글자가 들어간다.
표정 판정·터치 복귀·자동시작은 MochiSaver를 상속해 재사용한다.
"""
import base64
import math
import threading
import time
from pathlib import Path

import pyray as rl

from openpilot.cereal import car
from openpilot.selfdrive.ui.mici.onroad.mochi_saver import MochiSaver
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

# 그림은 GitHub 텍스트 푸시 제약 때문에 base64(.jpg.b64)로 두고,
# 처음 쓸 때 /tmp에 풀어 gui_app.texture로 불러온다.
_ASSET_DIR = Path(__file__).resolve().parents[3] / "assets" / "forest"
_CACHE_DIR = Path("/tmp/forest-saver-assets")

SCENE_FILES = {
  "driving": "forest/scene-driving.jpg",
  "decel": "forest/scene-decel.jpg",
  "emergency": "forest/scene-emergency.jpg",
  "accel": "forest/scene-accel.jpg",
  "lane_left": "forest/scene-lane-left.jpg",
  "lane_right": "forest/scene-lane-right.jpg",
  "blink_left": "forest/scene-blink-left.jpg",
  "blink_right": "forest/scene-blink-right.jpg",
  "start": "forest/scene-start.jpg",
  "engage": "forest/scene-engage.jpg",
  "disengage": "forest/scene-disengage.jpg",
  "reverse": "forest/scene-reverse.jpg",
  "traffic": "forest/scene-traffic.jpg",
  "autohold": "forest/scene-autohold.jpg",
  "hazard": "forest/scene-hazard.jpg",
}
BOUNCE_EXPRS = {"blink_left", "blink_right", "lane_left", "lane_right", "hazard"}
ZOOM_EXPRS = {"accel", "decel", "emergency"}  # 고양이버스 정면 등장 확대

# 네비 신호 표시 색 (C안: 글씨 주황 (255,140,0), 테두리 초록 (0,255,120))
NAVI_BADGE_RGB = (255, 140, 0)
NAVI_BORDER_RGB = (0, 255, 120)


class ForestImageSaver(MochiSaver):
  def __init__(self):
    super().__init__()
    self._textures: dict[str, rl.Texture] = {}
    self._hazard_until = 0.0  # 비상등(좌+우 동시) 래치 종료 시각
    self._blink_until = {"blink_left": 0.0, "blink_right": 0.0}
    self._blink_since = {"blink_left": None, "blink_right": None}
    self._both_since = None
    self._start_until = 0.0  # 출발 장면 유지 종료 시각
    self._was_stopped = False  # 정지 상태였는지 (출발 감지용 래치)
    self._prev_brake_hold = False  # 직전 오토홀드 상태 (해제 순간 감지용)
    self._brake_hold_until = 0.0  # 오토홀드 신호 짧은 끊김 래치 (장면 깜빡임 방지)
    self._traffic_until = 0.0  # 정지신호 인식 짧은 끊김 래치
    self._traffic_state = 0  # 신호등 배지 마지막 상태 (배지 깜빡임 방지)
    self._traffic_state_until = 0.0
    self._hidden_until = 0.0  # 터치로 잠깐 숨긴 뒤 다시 뜨는 시각
    # 장면 그림 PNG 변환을 미리 해 둔다 (처음 장면이 바뀔 때 멈칫 방지)
    threading.Thread(target=self._preconvert, daemon=True).start()

  def handle_mouse_event(self, ev) -> None:
    # 지브리 화면을 터치하면 주행 화면을 잠깐(10초) 보여주고 다시 돌아온다.
    # 모찌 기본 동작(터치하면 이번 운전 내내 안 뜸)이면 한 번 잘못 눌러도
    # 주행 중 내내 아무 장면도 안 나와 고장으로 보인다.
    if self.active and ev.left_pressed:
      self._hidden_until = time.monotonic() + 10.0
    super().handle_mouse_event(ev)

  def update(self) -> None:
    super().update()
    # 켜져 있고 주행 중이면, 터치로 숨긴 10초가 지난 뒤에는
    # 주행 장면을 포함해 항상 다시 표시한다.
    if self.enabled and ui_state.started and not self.active \
        and time.monotonic() >= self._hidden_until:
      self.active = True
      self._dismissed = False
      self._auto_started = True

  def _preconvert(self) -> None:
    for scene in SCENE_FILES.values():
      try:
        name = scene.split("/")[-1]
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        jpg = _CACHE_DIR / name
        if not jpg.exists() or jpg.stat().st_size == 0:
          jpg.write_bytes(base64.b64decode((_ASSET_DIR / (name + ".b64")).read_bytes()))
        png = jpg.with_suffix(".png")
        if not png.exists() or png.stat().st_size == 0:
          from PIL import Image
          Image.open(jpg).convert("RGB").save(png)
      except Exception:
        pass

  def _texture(self, expr: str, w: int, h: int) -> rl.Texture:
    if expr not in self._textures:
      name = SCENE_FILES.get(expr, SCENE_FILES["driving"]).split("/")[-1]
      _CACHE_DIR.mkdir(parents=True, exist_ok=True)
      jpg = _CACHE_DIR / name
      if not jpg.exists() or jpg.stat().st_size == 0:
        jpg.write_bytes(base64.b64decode((_ASSET_DIR / (name + ".b64")).read_bytes()))
      # 콤마 raylib는 JPG를 읽지 못한다(Data format not supported).
      # PIL로 PNG로 바꿔 캐시한 뒤 텍스처로 불러온다.
      png = jpg.with_suffix(".png")
      if not png.exists() or png.stat().st_size == 0:
        from PIL import Image
        Image.open(jpg).convert("RGB").save(png)
      self._textures[expr] = gui_app.texture(str(png), w, h, keep_aspect_ratio=False)
    return self._textures[expr]

  def _select_expression(self, now: float) -> None:
    # 주차 중 미리보기: /tmp/forest-preview.txt에 장면 이름을 쓰면
    # 정지 상태에서만 6초간 그 장면을 보여준다 (주행 신호를 속이지 않음).
    try:
      pf = Path("/tmp/forest-preview.txt")
      if pf.exists() and time.time() - pf.stat().st_mtime < 6:
        scene = pf.read_text().strip()
        cs0 = ui_state.sm["carState"]
        if scene in SCENE_FILES and (bool(cs0.standstill) or abs(float(cs0.vEgo)) < 0.5):
          if scene != self._expr:
            self._expr = scene
            self._expr_change_t = rl.get_time()
          return
    except Exception:
      pass
    # 모찌 로직을 먼저 돌려 인게이지/출발/오토홀드 상태 추적을 유지한다.
    # 단, 모찌 판정과 지브리 판정이 다르면 매 프레임 서로 덮어써
    # _expr_change_t가 계속 초기화되고(애니메이션 위상 리셋) 디버그 로그도
    # 매 프레임 찍힌다. 정지 중 신호대기/오토홀드에서 특히 심해 화면이
    # 깜빡여 보이므로, 최종 장면이 실제로 바뀔 때만 전환 시각을 갱신한다.
    prev_expr = self._expr
    prev_change_t = self._expr_change_t
    super()._select_expression(now)
    mochi_expr = self._expr
    # 단, 모찌 우선순위에서는 신호대기(traffic)·오토홀드·전환 장면이
    # 깜빡이/차선변경보다 위라, 정지 중 깜빡이를 켜도 장면이 안 바뀐다.
    # 숲 그림에서는 비상등 > 차선변경 > 깜빡이가 그 장면들을 이기게 한다.
    # (긴급제동/급감속/급가속/후진은 그대로 우선)
    if self._expr in ("emergency", "decel", "accel", "reverse"):
      return
    try:
      cs = ui_state.sm["carState"]
      left, right = bool(cs.leftBlinker), bool(cs.rightBlinker)
      # 실제 오토홀드(AVH) 상태. 모찌의 브레이크 밟았다 떼기 추정과 달리
      # 크루즈가 켜져 있어도, UI 시작 전에 이미 걸려 있어도 바로 잡힌다.
      brake_hold = bool(cs.brakeHoldActive)
      standstill = bool(cs.standstill)
      stopped = standstill or abs(float(cs.vEgo)) < 0.5
      gas = bool(cs.gasPressed)
      gear_drive = cs.gearShifter in (car.CarState.GearShifter.drive,
                                       car.CarState.GearShifter.low)
      traffic_state = int(ui_state.sm["longitudinalPlan"].trafficState)
    except Exception:
      left = right = False
      brake_hold = False
      standstill = False
      stopped = False
      gas = False
      gear_drive = False
      traffic_state = 0
    # 정지 중 오토홀드/정지신호 신호가 짧게 끊겼다 붙으면 장면이
    # traffic<->autohold<->driving으로 오가며 깜빡인다. 1.2초 래치로 흡수한다.
    if brake_hold and stopped:
      self._brake_hold_until = now + 1.2
    if traffic_state == 1 and stopped:
      self._traffic_until = now + 1.2
    effective_hold = brake_hold or now < self._brake_hold_until
    # 깜빡이 신호는 램프 점멸을 따라 꺼지는 구간이 있어 1.6초 래치한다.
    if left:
      self._blink_until["blink_left"] = now + 1.6
      if self._blink_since["blink_left"] is None:
        self._blink_since["blink_left"] = now
    elif now >= self._blink_until["blink_left"]:
      self._blink_since["blink_left"] = None
    if right:
      self._blink_until["blink_right"] = now + 1.6
      if self._blink_since["blink_right"] is None:
        self._blink_since["blink_right"] = now
    elif now >= self._blink_until["blink_right"]:
      self._blink_since["blink_right"] = None
    if left and right:
      self._hazard_until = now + 1.6
    elif (now < self._blink_until["blink_left"] and now < self._blink_until["blink_right"]
          and self._blink_since["blink_left"] is not None
          and self._blink_since["blink_right"] is not None
          and abs(self._blink_since["blink_left"] - self._blink_since["blink_right"]) < 0.9):
      # UI 프레임에서 양쪽 동시인 순간을 놓쳐도, 양쪽 래치가 겹치고
      # 켜진 시각이 가까우면 비상등으로 본다 (방향 전환은 시각이 멀다).
      self._hazard_until = now + 1.6
    # 출발 감지: 모찌 조건(직전 프레임 0.3 미만 + 현재 0.5 초과)은 속도가
    # 서서히 오르면 한 프레임에 그만큼 뛰지 않아 거의 안 걸린다.
    # 정지 래치를 두고, 정지 후 속도가 붙으면 출발 장면을 3초 보여준다.
    try:
      v_ego = abs(float(cs.vEgo))
    except Exception:
      v_ego = 0.0
    was_stopped = self._was_stopped
    if v_ego < 0.2 and (standstill or brake_hold or v_ego < 0.05):
      # 완전히 멈춘 경우만 출발 래치를 건다 (서행 중 가속과 구분)
      self._was_stopped = True
      was_stopped = True
    # 오토홀드에서 출발할 때는 가속페달을 밟아도 brakeHoldActive가
    # 잠깐 더 켜져 있고 속도는 아직 0이라, 속도만 기다리면 그 사이
    # 오토홀드 장면이 출발 장면 앞에 잠시 끼어 보인다. 그래서 D에서
    # 가속페달을 밟는 순간을 출발로 보고 바로 출발 장면으로 바꾼다.
    # 크루즈 재출발처럼 페달 없이 출발하면 오토홀드 해제 + 미세한
    # 속도 상승, 그 외에는 기존 속도 기준을 폴백으로 쓴다.
    hold_released = self._prev_brake_hold and not brake_hold
    if was_stopped and ((gas and gear_drive)
                              or (hold_released and v_ego > 0.1)
                              or v_ego > 0.3):
      self._start_until = now + 3.0
      self._was_stopped = False
      self._hold_until = 0.0
    self._prev_brake_hold = brake_hold
    expr = None
    if now < self._hazard_until:
      expr = "hazard"
    elif now < self._start_until:
      expr = "start"
    else:
      try:
        lp = ui_state.sm["lateralPlan"]
        # capnp enum은 int() 변환이 안 돼 .raw로 읽는다 (int()면 예외로 desire가 항상 0)
        desire = int(lp.desire.raw)  # Desire: turnLeft1 turnRight2 laneChangeLeft3 laneChangeRight4
        # 실제 차선변경 진행 상태도 함께 본다 (desire보다 일찍/늦게까지 잡힘)
        lc_state = int(lp.laneChangeState.raw)  # off0 pre1 starting2 finishing3
        lc_dir = int(lp.laneChangeDirection.raw)  # none0 left1 right2
      except Exception:
        desire = lc_state = lc_dir = 0
      # 실제 차선변경은 30km/h 이상 + 인게이지에서만 desire가 생겨
      # 주차 중에는 신호 자체가 없다. 정지 중 깜빡이를 2.5초 이상 켜 두면
      # 차선변경 장면을 미리보기로 보여준다.
      preview_left = (stopped and self._blink_since["blink_left"] is not None
                      and now - self._blink_since["blink_left"] >= 2.5
                      and now < self._blink_until["blink_left"])
      preview_right = (stopped and self._blink_since["blink_right"] is not None
                       and now - self._blink_since["blink_right"] >= 2.5
                       and now < self._blink_until["blink_right"])
      if desire == 3 or (lc_state != 0 and lc_dir == 1) or (preview_left and not preview_right):
        expr = "lane_left"
      elif desire == 4 or (lc_state != 0 and lc_dir == 2) or preview_right:
        expr = "lane_right"
      elif desire == 1:
        expr = "blink_left"
      elif desire == 2:
        expr = "blink_right"
      elif now < self._blink_until["blink_left"] and now < self._blink_until["blink_right"]:
        # 방향 전환 직후 양쪽 래치가 겹치면 더 최근 쪽을 쓴다
        expr = "blink_left" if self._blink_until["blink_left"] >= self._blink_until["blink_right"] else "blink_right"
      elif now < self._blink_until["blink_left"]:
        expr = "blink_left"
      elif now < self._blink_until["blink_right"]:
        expr = "blink_right"
    if expr is None:
      # 모찌 우선순위에서는 신호대기(traffic)가 오토홀드보다 위라, 정지신호
      # 인식값이 켜진 채 정지하면 오토홀드 장면이 가려져 안 나온다.
      # 숲 그림에서는 오토홀드가 신호대기를 이기게 한다. 단, 인게이지/해제/
      # 출발 전환 장면(AUTO START/STOP)은 잠깐 먼저 보여준다.
      if self._transient[0] and now < self._transient[1]:
        if mochi_expr in ("traffic", "autohold"):
          expr = self._transient[0]
      elif stopped and not gas and (effective_hold or now < self._hold_until):
        # 오토홀드 추정은 정지 중에만 쓴다. 출발 뒤에도 _hold_until이
        # 남아 있으면 움직이는 중에 오토홀드 장면이 다시 끼어 보인다.
        expr = "autohold"
      elif stopped and not gas and now < self._traffic_until:
        # 정지신호 인식이 짧게 끊겨도 신호대기 장면을 유지한다.
        expr = "traffic"
      elif mochi_expr == "autohold" and (gas or not stopped):
        # 모찌 로직이 이미 오토홀드로 정해 둔 경우에도, 가속 중이거나
        # 움직이기 시작했으면 오토홀드 장면을 남기지 않는다.
        expr = "driving"
    final_expr = expr if expr is not None else mochi_expr
    if final_expr != prev_expr:
      self._expr = final_expr
      self._expr_change_t = rl.get_time()
      try:
        with open("/tmp/forest-debug.log", "a") as f:
          f.write(f"{time.strftime('%H:%M:%S')} expr={final_expr} mochi={mochi_expr} L={left} R={right} hold={brake_hold} gas={gas} v={v_ego:.2f}\n")
      except Exception:
        pass
    else:
      # 최종 장면이 그대로면 모찌 판정이 초기화한 전환 시각을 되돌린다.
      self._expr = final_expr
      self._expr_change_t = prev_change_t

  def _draw_face(self, rect: rl.Rectangle, t: float) -> None:
    expr = self._expr
    tex = self._texture(expr, int(rect.width), int(rect.height))
    bounce = abs(math.sin(t * 6.0)) * 18.0 if expr in BOUNCE_EXPRS else 0.0
    age = t - self._expr_change_t
    scale = 1.0
    if expr in ZOOM_EXPRS:
      scale = 0.82 + 0.18 * min(age / 0.6, 1.0)
    rotation = 0.0
    if expr in ("blink_left", "blink_right"):
      # 우산 기울기: 화면 전체를 깜빡이 방향으로 살짝 회전 (밝을수록 더 기욺)
      direction = -1 if expr == "blink_left" else 1
      s = (math.sin(age * math.pi * 2 - math.pi / 2) + 1) / 2
      a = 0.16 + 0.84 * (s ** 0.6)
      rotation = direction * (1.2 + 2.6 * a)  # raylib 회전각: 시계 방향 양수
      scale = max(scale, 1.06)  # 회전 시 검은 모서리 방지
    dw, dh = rect.width * scale, rect.height * scale
    origin = rl.Vector2(dw / 2, dh * 0.92)
    dst = rl.Rectangle(rect.x + rect.width / 2, rect.y + rect.height * 0.92 - bounce, dw, dh)
    src = rl.Rectangle(0, 0, float(tex.width), float(tex.height))
    rl.draw_texture_pro(tex, src, dst, origin, rotation, rl.WHITE)
    self._draw_overlays(rect, t, expr)

  def _draw_overlays(self, rect: rl.Rectangle, t: float, expr: str) -> None:
    if expr in ("blink_left", "blink_right"):
      self._draw_umbrella_blinker(rect, t, -1 if expr == "blink_left" else 1)
    if expr in ("lane_left", "lane_right"):
      self._draw_flutter_leaves(rect, t, -1 if expr == "lane_left" else 1)
    self._draw_egpu_badge(rect, t)
    self._draw_navi_badge(rect)
    self._draw_traffic_badge(rect)
    self._draw_speed_badge(rect)
    self._draw_cruise_badge(rect)
    self._draw_decel_reason_badge(rect, t)
    try:
      pf = Path("/tmp/forest-preview.txt")
      if pf.exists() and time.time() - pf.stat().st_mtime < 6:
        s = min(rect.width / 2160.0, rect.height / 1080.0)
        font = gui_app.font(FontWeight.BOLD)
        label = "미리보기"
        tw = measure_text_cached(font, label, int(54 * s)).x
        x = rect.x + (rect.width - tw) / 2
        rl.draw_rectangle_rounded(rl.Rectangle(x - 36 * s, rect.y + rect.height - 300 * s, tw + 72 * s, 92 * s), 0.4, 12, rl.Color(10, 14, 24, 190))
        rl.draw_text_ex(font, label, rl.Vector2(x, rect.y + rect.height - 282 * s), int(54 * s), 0, rl.Color(255, 230, 160, 255))
    except Exception:
      pass
    if expr == "engage":
      self._draw_neon_text(rect, "AUTO START", (60, 255, 140), t)
    elif expr == "disengage":
      self._draw_neon_text(rect, "AUTO STOP", (255, 70, 70), t)

  def _draw_egpu_badge(self, rect: rl.Rectangle, t: float) -> None:
    """eGPU 표시 (왼쪽 위): 활성 흰색 / 붙는 중 노랑 점멸 / 오류 빨강 / 없음 회색."""
    if ui_state.usbgpu_startup_failed:
      rgb, label = (255, 60, 60), "eGPU !"
    elif ui_state.usbgpu_active:
      rgb, label = (255, 255, 255), "eGPU"
    elif ui_state.usbgpu_loading or ui_state.usbgpu_present:
      blink = 0.45 + 0.55 * abs(math.sin(t * 3.0))
      rgb, label = (255, int(210 * blink), 40), "eGPU..."
    else:
      rgb, label = (130, 130, 140), "eGPU -"
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    x, y = rect.x + 36 * s, rect.y + 30 * s
    font = gui_app.font(FontWeight.BOLD)
    size = int(68 * s)
    tw = measure_text_cached(font, label, size).x
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, tw + 132 * s, 104 * s), 0.5, 12,
                              rl.Color(10, 14, 24, 190))
    rl.draw_circle(int(x + 50 * s), int(y + 52 * s), int(25 * s), rl.Color(*rgb, 255))
    rl.draw_circle(int(x + 50 * s), int(y + 52 * s), int(37 * s), rl.Color(*rgb, 70))
    rl.draw_text_ex(font, label, rl.Vector2(x + 94 * s, y + 15 * s), size, 0,
                    rl.Color(*rgb, 255))

  def _draw_navi_badge(self, rect: rl.Rectangle) -> None:
    """네비 신호 표시 (오른쪽 위 신호등 배지 바로 왼쪽): 'Navi' 글자와 색으로 보여준다.

    판정은 기본 화면 HUD의 NAVI 배지와 같은 기준을 쓴다
    (hud_renderer.py / deceleration_source.external_navigation_connected):
    - 새 방식: carrotNavi 메시지가 살아 있고(alive: 2Hz 서비스라 마지막 수신 5초 이내)
      유효하며 connected=True
    - 옛 방식(UDP 7713): carrotMan.remote에 접속한 폰 주소가 들어 있음
    둘 중 하나라도 참이면 주황 'Navi' 배지와 화면 전체를 감싸는
    초록 테두리를 표시하고, 아니면 아무것도 그리지 않는다.
    """
    connected = False
    try:
      sm = ui_state.sm
      carrot_navi_connected = bool(
        sm.alive["carrotNavi"]
        and sm.valid["carrotNavi"]
        and getattr(sm["carrotNavi"], "connected", False)
      )
      legacy_connected = bool(str(getattr(sm["carrotMan"], "remote", "") or "").strip())
      connected = carrot_navi_connected or legacy_connected
    except Exception:
      connected = False
    if not connected:
      return
    rgb = NAVI_BADGE_RGB
    label = "Navi"
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    # 화면 전체를 감싸는 초록 테두리. 배지들은 가장자리에서 30*s 이상
    # 떨어져 있어, 이 굵기(14*s)로는 속도/신호등 등 기존 배지를 가리지 않는다.
    border = max(6.0, 14 * s)
    rl.draw_rectangle_lines_ex(
      rl.Rectangle(rect.x + border / 2, rect.y + border / 2,
                   rect.width - border, rect.height - border),
      border, rl.Color(*NAVI_BORDER_RGB, 255))
    font = gui_app.font(FontWeight.BOLD)
    size = int(68 * s)
    tw = measure_text_cached(font, label, size).x
    badge_w = tw + 132 * s
    # 신호등 배지(x = 오른쪽 끝 - 144 - 36, y = 30) 바로 왼쪽에 20 간격으로 붙인다
    traffic_x = rect.x + rect.width - 144 * s - 36 * s
    x, y = traffic_x - 20 * s - badge_w, rect.y + 30 * s
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, badge_w, 104 * s), 0.5, 12,
                              rl.Color(10, 14, 24, 190))
    rl.draw_circle(int(x + 50 * s), int(y + 52 * s), int(37 * s), rl.Color(*rgb, 70))
    rl.draw_circle(int(x + 50 * s), int(y + 52 * s), int(25 * s), rl.Color(*rgb, 255))
    rl.draw_text_ex(font, label, rl.Vector2(x + 94 * s, y + 15 * s), size, 0,
                    rl.Color(*rgb, 255))

  def _draw_traffic_badge(self, rect: rl.Rectangle) -> None:
    """정지신호 인식 표시 (오른쪽 위 신호등): 빨간불 인식=빨강, 초록=초록, 그 외 흐리게."""
    try:
      state = int(ui_state.sm["longitudinalPlan"].trafficState)
    except Exception:
      state = 0
    # 인식값이 짧게 0으로 끊기면 배지가 깜빡이므로 마지막 상태를 1.2초 유지한다.
    now = rl.get_time()
    if state != 0:
      self._traffic_state = state
      self._traffic_state_until = now + 1.2
    elif now < self._traffic_state_until:
      state = self._traffic_state
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    w, h = 144 * s, 352 * s
    x, y = rect.x + rect.width - w - 36 * s, rect.y + 30 * s
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.28, 12, rl.Color(5, 8, 16, 225))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x, y, w, h), 0.28, 12, max(2, int(4 * s)),
                                       rl.Color(220, 235, 255, 150))
    lamps = [(255, 35, 35) if state == 1 else (70, 32, 32),
             (255, 165, 0) if state == 3 else (72, 55, 28),
             (0, 255, 120) if state == 2 else (28, 68, 45)]
    for i, rgb in enumerate(lamps):
      cx, cy = x + w / 2, y + (64 + i * 112) * s
      active = (i == 0 and state == 1) or (i == 2 and state == 2) or (i == 1 and state == 3)
      if active:
        rl.draw_circle(int(cx), int(cy), int(64 * s), rl.Color(*rgb, 95))
        rl.draw_circle(int(cx), int(cy), int(50 * s), rl.Color(255, 255, 255, 235))
      rl.draw_circle(int(cx), int(cy), int(44 * s), rl.Color(*rgb, 255))
      if active:
        rl.draw_circle(int(cx - 14 * s), int(cy - 14 * s), int(13 * s), rl.Color(255, 255, 255, 190))

  def _draw_speed_badge(self, rect: rl.Rectangle) -> None:
    """현재 속도 표시 (왼쪽 아래): km/h 큰 숫자."""
    try:
      kmh = max(0, int(round(float(ui_state.sm["carState"].vEgo) * 3.6)))
    except Exception:
      return
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    font = gui_app.font(FontWeight.BOLD)
    num, unit = str(kmh), "km/h"
    num_size, unit_size = int(162 * s), int(68 * s)
    nw = measure_text_cached(font, num, num_size).x
    uw = measure_text_cached(font, unit, unit_size).x
    w, h = nw + uw + 118 * s, 216 * s
    x, y = rect.x + 36 * s, rect.y + rect.height - h - 30 * s
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.32, 12,
                              rl.Color(10, 14, 24, 190))
    rl.draw_text_ex(font, num, rl.Vector2(x + 46 * s, y + 24 * s), num_size, 0,
                    rl.Color(255, 255, 255, 255))
    rl.draw_text_ex(font, unit, rl.Vector2(x + 62 * s + nw, y + 118 * s), unit_size, 0,
                    rl.Color(190, 220, 255, 255))

  def _draw_cruise_badge(self, rect: rl.Rectangle) -> None:
    """크루즈 목표 속도 표시 (오른쪽 아래): 설정 속도 km/h, 꺼져 있으면 흐리게."""
    try:
      cs = ui_state.sm["carState"]
      # vCruiseCluster/vCruise는 km/h 단위 (계기판 표시값 우선)
      target = float(getattr(cs, "vCruiseCluster", 0.0) or 0.0)
      if target <= 0:
        target = float(getattr(cs, "vCruise", 0.0) or 0.0)
      enabled = bool(cs.cruiseState.enabled)
    except Exception:
      return
    is_set = 0 < target < 255
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    font = gui_app.font(FontWeight.BOLD)
    label, num, unit = "목표", (str(int(round(target))) if is_set else "--"), "km/h"
    label_size, num_size, unit_size = int(64 * s), int(162 * s), int(68 * s)
    lw = measure_text_cached(font, label, label_size).x
    nw = measure_text_cached(font, num, num_size).x
    uw = measure_text_cached(font, unit, unit_size).x
    w, h = lw + nw + uw + 164 * s, 216 * s
    x, y = rect.x + rect.width - w - 36 * s, rect.y + rect.height - h - 30 * s
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.32, 12,
                              rl.Color(10, 14, 24, 190))
    main = (140, 255, 190) if (is_set and enabled) else (170, 180, 195)
    rl.draw_text_ex(font, label, rl.Vector2(x + 46 * s, y + 124 * s), label_size, 0,
                    rl.Color(190, 220, 255, 255))
    rl.draw_text_ex(font, num, rl.Vector2(x + 70 * s + lw, y + 24 * s), num_size, 0,
                    rl.Color(*main, 255))
    rl.draw_text_ex(font, unit, rl.Vector2(x + 86 * s + lw + nw, y + 118 * s), unit_size, 0,
                    rl.Color(190, 220, 255, 255))

  # 감속 이유(desiredSource) 한글 이름: 갑자기 속도가 낮아지는 이유 표시용
  _DECEL_SOURCE_LABELS = {
    "vturn": "커브", "route": "경로 턴", "turn": "턴", "atc": "턴",
    "atc2": "다음 턴", "cam": "카메라", "section": "구간단속",
    "bump": "방지턱", "road": "제한속도", "school": "어린이보호",
    "hda": "순정 내비", "hda_section": "순정 구간", "hda_curve": "순정 커브",
    "hda_ramp": "램프", "hda_atc": "순정 턴", "model": "모델",
    "police": "경찰", "waze": "제보", "gas": "가속페달",
  }

  def _draw_decel_reason_badge(self, rect: rl.Rectangle, t: float) -> None:
    """감속 이유 표시 (위쪽 가운데): 속도제어가 목표 속도를 낮추고 있을 때만
    '감속 이유 커브 45 km/h'처럼 왜 느려지는지 보여준다.
    값은 carrotMan.desiredSpeed/desiredSource(최종 감속 후보)와
    vTurnSpeed(비전 커브 턴 속도, 부호=방향)에서 읽는다."""
    try:
      cm = ui_state.sm["carrotMan"]
      desired = int(cm.desiredSpeed)
      source = str(cm.desiredSource or "")
      vturn = abs(int(cm.vTurnSpeed))
      cs = ui_state.sm["carState"]
      ego_kph = float(cs.vEgo) * 3.6
      cruise_kph = float(getattr(cs, "vCruiseCluster", 0.0) or 0.0)
    except Exception:
      return
    # 실제로 속도를 끌어내리고 있을 때만 표시 (목표보다 3km/h 이상 낮음)
    ref = max(ego_kph, cruise_kph if 0 < cruise_kph < 255 else 0.0)
    if not (0 < desired < 200 and desired < ref - 3):
      # desired가 없어도 커브 턴 속도가 현재보다 한참 낮으면 그걸 보여준다
      if 0 < vturn < 120 and vturn < ego_kph - 3:
        desired, source = vturn, "vturn"
      else:
        return
    label = self._DECEL_SOURCE_LABELS.get(source, source or "속도제어")
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    font = gui_app.font(FontWeight.BOLD)
    head, num, unit = "감속 이유", label, f"{desired} km/h"
    head_size, main_size = int(54 * s), int(92 * s)
    hw = measure_text_cached(font, head, head_size).x
    lw = measure_text_cached(font, num, main_size).x
    uw = measure_text_cached(font, unit, main_size).x
    w, h = hw + lw + uw + 180 * s, 150 * s
    x, y = rect.x + (rect.width - w) / 2, rect.y + 30 * s
    pulse = 0.75 + 0.25 * abs(math.sin(t * 2.5))
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.36, 12,
                              rl.Color(24, 14, 10, int(205 * pulse)))
    rl.draw_text_ex(font, head, rl.Vector2(x + 42 * s, y + 72 * s), head_size, 0,
                    rl.Color(255, 190, 120, 255))
    rl.draw_text_ex(font, num, rl.Vector2(x + 66 * s + hw, y + 26 * s), main_size, 0,
                    rl.Color(255, 255, 255, 255))
    rl.draw_text_ex(font, unit, rl.Vector2(x + 90 * s + hw + lw, y + 26 * s), main_size, 0,
                    rl.Color(255, 210, 130, 255))

  def _draw_neon_text(self, rect: rl.Rectangle, text: str, rgb, t: float) -> None:
    """AUTO START/STOP 네온 글자 맥동 (아래 가운데)."""
    s = min(rect.width / 2160.0, rect.height / 1080.0)
    pulse = 0.72 + 0.28 * math.sin(t * 5.0)
    font = gui_app.font(FontWeight.BOLD)
    size = int(120 * s)
    tw = measure_text_cached(font, text, size).x
    x = rect.x + (rect.width - tw) / 2
    y = rect.y + rect.height - 190 * s
    for grow, alpha in [(10, 50), (6, 90), (3, 150)]:
      for dx, dy in [(-grow, 0), (grow, 0), (0, -grow), (0, grow)]:
        rl.draw_text_ex(font, text, rl.Vector2(x + dx * s, y + dy * s), size, 0,
                        rl.Color(*rgb, int(alpha * pulse)))
    rl.draw_text_ex(font, text, rl.Vector2(x, y), size, 0,
                    rl.Color(255, 255, 255, int(255 * pulse)))

  def _draw_umbrella_blinker(self, rect: rl.Rectangle, t: float, direction: int) -> None:
    """깜빡이 우산 연출: 큰 화살표 대신 그림 속 우산 가장자리 네온이
    깜빡이 방향으로 살짝 이동하며 흐르고, 화면이 방향 쪽으로 기울어
    (_draw_face 회전) 우산이 기우는 느낌을 낸다.
    밝은 빛줄기가 캐노피 곡선을 따라 반대쪽 끝에서 방향 쪽 끝으로 흘러가고
    (1초 깜빡이 주기마다 한 번), 네온 전체도 방향 쪽으로 살짝 밀렸다 돌아온다.
    실제 깜빡이 리듬(0.5초 켜짐/0.5초 꺼짐, 모찌 셰브론과 동일)에 맞춰 맥동하고,
    꺼진 구간에도 옅게 남아 방향이 계속 읽힌다. 도형만 사용."""
    age = t - self._expr_change_t
    s = (math.sin(age * math.pi * 2 - math.pi / 2) + 1) / 2
    a = 0.16 + 0.84 * (s ** 0.6)  # 네온 강도 0.16~1.0
    phase = age % 1.0  # 흐름 위상
    u_center = phase if direction > 0 else 1.0 - phase
    shift_fx = direction * 0.006 * math.sin(phase * math.pi)  # 네온 전체 살짝 이동

    def flow_gain(u: float) -> float:
      return 0.35 + 0.65 * math.exp(-((u - u_center) / 0.20) ** 2)

    w, h = rect.width, rect.height
    rotation = math.radians(direction * (1.2 + 2.6 * a))
    pivot_x, pivot_y = rect.x + w / 2, rect.y + h * 0.92
    cos_r, sin_r = math.cos(rotation), math.sin(rotation)

    def pt(fx: float, fy: float) -> rl.Vector2:
      # 그림 비율 좌표 -> 회전 적용 화면 좌표 (텍스처 확대 1.06 근사 포함)
      x = rect.x + w * (0.5 + (fx + shift_fx - 0.5) * 1.06)
      y = rect.y + h * (0.92 + (fy - 0.92) * 1.06)
      dx, dy = x - pivot_x, y - pivot_y
      return rl.Vector2(pivot_x + dx * cos_r - dy * sin_r,
                        pivot_y + dx * sin_r + dy * cos_r)

    # 캐노피 윗곡선 (양끝 0.432/0.605, 끝 높이 0.318, 꼭대기 0.252)
    top = []
    for i in range(25):
      tt = i / 24
      fx = 0.432 + (0.605 - 0.432) * tt
      fy = 0.318 - (0.318 - 0.252) * (1 - (2 * tt - 1) ** 2)
      top.append(pt(fx, fy))
    # 아래 물결 가장자리 (스캘럽 6개, 각 중심의 u 위치 함께 보관)
    scallops = []
    for i in range(6):
      cx = 0.432 + (0.605 - 0.432) * (i + 0.5) / 6
      sr = (0.605 - 0.432) / 6 / 2
      scallops.append(((i + 0.5) / 6,
                       [pt(cx + sr * math.cos(math.radians(180 * k / 6)),
                           0.318 + sr * 0.45 * (h / w) * math.sin(math.radians(180 * k / 6)))
                        for k in range(7)]))
    # 네온 글로우 겹 + 밝은 코어: 선분별 알파로 빛줄기 흐름 표현
    for width, rgb, base_a in [(max(13.0, w / 72), (255, 115, 20), 140),
                               (max(9.0, w / 115), (255, 160, 60), 210),
                               (max(5.0, w / 210), (255, 240, 215), 255)]:
      for i, (p0, p1) in enumerate(zip(top, top[1:])):
        u = (i + 0.5) / (len(top) - 1)
        col = rl.Color(*rgb, int(base_a * a * flow_gain(u)))
        rl.draw_line_ex(p0, p1, width, col)
      for u, arc in scallops:
        col = rl.Color(*rgb, int(base_a * a * flow_gain(u)))
        for p0, p1 in zip(arc, arc[1:]):
          rl.draw_line_ex(p0, p1, max(2.0, width - 2), col)
    # 방향 쪽 가장자리에서 튀는 빗방울 네온 점: 위상에 맞춰 방향 쪽으로 이동·소멸
    for i in range(6):
      frac = i / 5
      ang = math.radians(180 + 150 * frac) if direction < 0 else math.radians(360 - 150 * frac)
      drift = (phase + i / 6) % 1.0
      fx = 0.5185 + 0.0865 * (1.04 + 0.10 * drift) * math.cos(ang)
      fy = 0.318 + 0.075 * (1.08 + 0.10 * drift) * math.sin(ang)
      rl.draw_circle_v(pt(fx, fy),
                       max(3.0, w * 0.0045 * (0.6 + 0.6 * a) * (1.0 - 0.4 * drift)),
                       rl.Color(255, 185, 95, int(235 * a * (1.0 - 0.55 * drift))))

  def _draw_flutter_leaves(self, rect: rl.Rectangle, t: float, direction: int) -> None:
    """차선변경 나뭇잎 휘날림: 작은 나뭇잎들이 바람에 방향 쪽으로 날아가며
    위아래로 펄럭이고 빙글빙글 돈다. 뾰족한 잎 모양 삼각형 부채꼴 + 잎맥, 도형만 사용."""
    age = t - self._expr_change_t
    w, h = rect.width, rect.height
    # (시작 위치, 높이, 속도, 위상, 색) 고정 배치 — 미리보기와 같은 식
    leaves = [
      (0.08, 0.18, 0.82, 0.7, (96, 205, 110)), (0.31, 0.42, 0.64, 2.4, (140, 225, 130)),
      (0.55, 0.25, 0.95, 4.1, (190, 235, 150)), (0.72, 0.60, 0.58, 1.3, (120, 200, 90)),
      (0.18, 0.68, 0.88, 5.2, (140, 225, 130)), (0.44, 0.74, 0.70, 3.0, (96, 205, 110)),
      (0.63, 0.12, 0.60, 5.8, (190, 235, 150)), (0.85, 0.35, 0.92, 0.2, (120, 200, 90)),
      (0.26, 0.55, 0.76, 4.7, (96, 205, 110)), (0.50, 0.48, 0.66, 1.9, (140, 225, 130)),
      (0.90, 0.70, 0.84, 3.6, (190, 235, 150)), (0.05, 0.80, 0.62, 2.9, (120, 200, 90)),
    ]
    for seed_x, seed_y, speed, ph, rgb in leaves:
      prog = (seed_x + age * 0.22 * speed) % 1.15
      x = rect.x + (prog if direction > 0 else 1.0 - prog) * w
      y = rect.y + h * seed_y + math.sin(age * 3.1 * speed + ph) * h * 0.035 - prog * h * 0.05
      rot = age * 4.2 * speed + ph
      lw = w * 0.020 * speed
      lh = lw * 0.42 * abs(math.cos(rot)) + 2
      ca, sa = math.cos(rot * 0.7), math.sin(rot * 0.7)
      fade = min(1.0, prog * 6, max(0.0, 1.12 - prog) * 6)
      if fade <= 0:
        continue
      col = rl.Color(*rgb, int(225 * fade))
      # 뾰족한 잎 윤곽점
      pts = []
      for i in range(13):
        u = i / 12
        lx, ly = (u - 0.5) * 2 * lw, math.sin(u * math.pi) * lh
        pts.append(rl.Vector2(x + lx * ca - ly * sa, y + lx * sa + ly * ca))
      for i in range(12, -1, -1):
        u = i / 12
        lx, ly = (u - 0.5) * 2 * lw, -math.sin(u * math.pi) * lh
        pts.append(rl.Vector2(x + lx * ca - ly * sa, y + lx * sa + ly * ca))
      center = rl.Vector2(x, y)
      # 그림자 (아래로 오프셋, 반투명)
      sh_col = rl.Color(0, 8, 4, int(110 * fade))
      sh_c = rl.Vector2(x + 8, y + 14)
      for p0, p1 in zip(pts, pts[1:] + pts[:1]):
        rl.draw_triangle(sh_c, rl.Vector2(p0.x + 8, p0.y + 14),
                         rl.Vector2(p1.x + 8, p1.y + 14), sh_col)
      for p0, p1 in zip(pts, pts[1:] + pts[:1]):
        # 그라데이션 근사: 아래쪽 절반은 어둡게, 위쪽은 밝게
        shade = 0.55 if (p0.y + p1.y) / 2 > y else 1.15
        c = rl.Color(min(255, int(rgb[0] * shade)), min(255, int(rgb[1] * shade)),
                     min(255, int(rgb[2] * shade)), int(225 * fade))
        rl.draw_triangle(center, p0, p1, c)
      rl.draw_line_ex(rl.Vector2(x - lw * ca, y - lw * sa),
                      rl.Vector2(x + lw * ca, y + lw * sa), 3,
                      rl.Color(240, 255, 220, int(225 * fade)))
      # 곁맥: 중심맥에서 끝 쪽으로 비스듬히
      for i in range(1, 6):
        u = i / 6
        bx = x + (u - 0.5) * 2 * lw * ca
        by = y + (u - 0.5) * 2 * lw * sa
        spread = math.sin(u * math.pi) * lh * 0.8
        for sgn in (-1, 1):
          ex = bx + lw * 0.34 * ca - sgn * spread * sa
          ey = by + lw * 0.34 * sa + sgn * spread * ca
          rl.draw_line_ex(rl.Vector2(bx, by), rl.Vector2(ex, ey), 2,
                          rl.Color(225, 250, 205, int(200 * fade)))
