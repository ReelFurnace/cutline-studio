"use strict";
(() => {

// ReelFurnace public-furnace-geometry port.
const controls = "a[href],button,input,textarea,select,summary,[role='button'],[role='link']";
const pad = 8;
const home = { x: 0, y: 0 };
function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
}
function measure(stage, button) {
    const { left, top, right, bottom } = stage.getBoundingClientRect();
    const { offsetLeft, offsetTop, offsetWidth, offsetHeight } = button;
    const visibleControls = [];
    for (const control of document.querySelectorAll(controls)) {
        if (control === button)
            continue;
        const rect = control.getBoundingClientRect();
        if (rect.width > 0 &&
            rect.height > 0 &&
            rect.bottom >= top &&
            rect.top <= bottom &&
            rect.right >= left &&
            rect.left <= right) {
            visibleControls.push(rect);
        }
    }
    return {
        anchor: { x: left + offsetLeft, y: top + offsetTop },
        size: { x: offsetWidth, y: offsetHeight },
        bounds: {
            left: Math.min(0, pad - offsetLeft),
            right: Math.max(0, stage.clientWidth - offsetLeft - offsetWidth - pad),
            top: Math.min(0, pad - offsetTop),
            bottom: 0,
        },
        controls: visibleControls,
    };
}
function clear(layout, point) {
    const left = layout.anchor.x + point.x;
    const top = layout.anchor.y + point.y;
    return !layout.controls.some((rect) => left < rect.right + pad &&
        left + layout.size.x + pad > rect.left &&
        top < rect.bottom + pad &&
        top + layout.size.y + pad > rect.top);
}
function interpolate(from, to, progress) {
    return { x: from.x + (to.x - from.x) * progress, y: from.y + (to.y - from.y) * progress };
}
function distance(a, b) {
    return Math.hypot(a.x - b.x, a.y - b.y);
}
function clearPath(layout, from, to) {
    const samples = Math.max(1, Math.ceil(distance(from, to) / pad));
    let leavingOverlap = !clear(layout, from);
    for (let step = 1; step <= samples; step += 1) {
        if (clear(layout, interpolate(from, to, step / samples)))
            leavingOverlap = false;
        else if (!leavingOverlap)
            return false;
    }
    return !leavingOverlap;
}
function floorNear(layout, x) {
    const { left, right } = layout.bounds;
    const start = clamp(x, left, right);
    for (let delta = 0; delta <= right - left; delta += 16) {
        const before = { x: Math.max(left, start - delta), y: 0 };
        const after = { x: Math.min(right, start + delta), y: 0 };
        if (clear(layout, before))
            return before;
        if (clear(layout, after))
            return after;
    }
    // No space on the floor. Keep the overlay passive over underlying controls.
    return { x: start, y: 0 };
}
function nearbyDetour(layout, from) {
    const { left, right, top } = layout.bounds;
    const upper = Math.max(top, -240, from.y - 105);
    const lower = Math.min(0, from.y + 105);
    // Rows of controls can block every long path along the bottom.
    const candidates = [
        { x: from.x, y: upper },
        { x: clamp(from.x - 146, left, right), y: from.y },
        { x: clamp(from.x + 146, left, right), y: from.y },
        { x: from.x, y: lower },
    ];
    return candidates.find((to) => distance(from, to) >= 27 && clearPath(layout, from, to)) ?? null;
}
function roamingTarget(layout, from) {
    const { left, right, top } = layout.bounds;
    const middle = (left + right) / 2;
    const edge = from.x > middle ? right : left;
    const margin = Math.abs(edge - from.x) <= 95;
    const exploreMargin = margin && from.y === 0 && Math.random() < 0.45;
    if (!exploreMargin &&
        distance(from, home) >= 27 &&
        Math.random() < 0.16 &&
        clearPath(layout, from, home)) {
        return interpolate(from, home, Math.min(1, 345 / distance(from, home)));
    }
    for (let attempt = 0; attempt < 10; attempt += 1) {
        const target = exploreMargin && attempt < 3
            ? { x: edge, y: Math.max(top, -65 - Math.random() * 130) }
            : { x: left + Math.random() * (right - left), y: 0 };
        const length = distance(from, target);
        if (length < 27)
            continue;
        const next = interpolate(from, target, Math.min(1, 345 / length));
        if (clearPath(layout, from, next))
            return next;
    }
    return nearbyDetour(layout, from);
}

// ReelFurnace public-furnace-volley port.
const furnaceShots = [0, 1, 2, 3, 4];
const cadence = 420;
const release = 250;
const flightTime = 920;
const cursorGlowTime = 790;
const neutral = { x: 80, y: 72 };
const crown = { x: 59, y: 26 };
const reach = { x: 83, y: 52 };
function mixture(a, b, t) {
    return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t };
}
function touches(cursor, before, after) {
    const dx = after.x - before.x;
    const dy = after.y - before.y;
    const t = clamp(((cursor.x - before.x) * dx + (cursor.y - before.y) * dy) / (dx * dx + dy * dy || 1), 0, 1);
    const nearest = mixture(before, after, t);
    return Math.hypot(cursor.x - nearest.x, cursor.y - nearest.y) <= 13;
}
function readHand(mascot, side) {
    const hand = mascot.querySelector(`[data-furnace-hand="${side}"]`);
    const arm = hand?.querySelector("path");
    const mitt = hand?.querySelector("[data-furnace-mitt]");
    const ember = hand?.querySelector("[data-furnace-pickup]");
    return arm && mitt && ember ? { arm, mitt, ember } : null;
}
class FurnaceVolley {
    mascot;
    stage;
    shots;
    hands;
    frame = 0;
    glowUntil = 0;
    hand = null;
    constructor(mascot, stage) {
        this.mascot = mascot;
        this.stage = stage;
        this.shots = [...mascot.querySelectorAll("[data-furnace-projectile]")].map((element) => ({ element }));
        this.hands = { left: readHand(mascot, "left"), right: readHand(mascot, "right") };
    }
    start(target) {
        this.stop();
        this.mascot.setAttribute("data-mascot-burst", "");
        const started = performance.now();
        const frame = (now) => {
            const elapsed = now - started;
            const cursor = target();
            const box = this.mascot.getBoundingClientRect();
            this.shots.forEach((shot, index) => {
                this.updateShot(shot, elapsed - index * cadence, now, cursor, box);
            });
            this.updateCursorGlow(now, cursor);
            this.frame = requestAnimationFrame(frame);
        };
        this.frame = requestAnimationFrame(frame);
    }
    stop() {
        if (!this.mascot.hasAttribute("data-mascot-burst"))
            return;
        cancelAnimationFrame(this.frame);
        this.mascot.removeAttribute("data-mascot-burst");
        this.glowUntil = 0;
        this.updateCursorGlow(0, neutral);
        this.drawHands(null, neutral, false);
        for (const shot of this.shots) {
            delete shot.side;
            delete shot.flight;
            shot.element.removeAttribute("data-volley-fired");
            shot.element.removeAttribute("data-shot-spent");
            shot.element.removeAttribute("transform");
            shot.element.style.removeProperty("--shot-travel");
            shot.element.style.removeProperty("--shot-alpha");
        }
    }
    updateShot(shot, age, now, cursor, box) {
        if (age < 0)
            return;
        if (age < cadence) {
            shot.side ??= cursor.x < box.left + box.width * 0.5 ? "left" : "right";
            this.animateHand(shot.side, age);
        }
        if (age < release || shot.element.hasAttribute("data-shot-spent"))
            return;
        if (!shot.flight && shot.side)
            this.fire(shot, shot.side, box, cursor, now);
        if (shot.flight)
            this.fly(shot, shot.flight, now, cursor);
    }
    animateHand(side, age) {
        if (age < 135) {
            this.drawHands(side, mixture(neutral, crown, age / 135), age >= 115);
        }
        else if (age < release) {
            this.drawHands(side, mixture(crown, reach, (age - 135) / (release - 135)), true);
        }
        else {
            this.drawHands(side, mixture(reach, neutral, clamp((age - release) / 140, 0, 1)), false);
        }
    }
    drawHands(side, position, holding) {
        if (this.hand && this.hand !== side)
            this.drawHand(this.hand, neutral, false);
        if (side)
            this.drawHand(side, position, holding);
        this.hand = side;
    }
    drawHand(side, { x, y }, holding) {
        const hand = this.hands[side];
        if (!hand)
            return;
        hand.arm.setAttribute("d", `M67 65 Q${(67 + x) / 2 + 6} ${(65 + y) / 2} ${x} ${y}`);
        hand.mitt.setAttribute("transform", `translate(${x} ${y})`);
        hand.ember.toggleAttribute("data-held-ember", holding);
    }
    fire(shot, side, box, cursor, now) {
        const handX = side === "left" ? 96 - reach.x : reach.x;
        const density = Math.max(box.width, 1) / 96;
        const origin = { x: box.left + handX * density, y: box.top + reach.y * density };
        const angle = Math.atan2(cursor.y - origin.y, cursor.x - origin.x);
        const length = clamp(Math.hypot(cursor.x - origin.x, cursor.y - origin.y) / density, 45, 300);
        const end = {
            x: origin.x + Math.cos(angle) * length * density,
            y: origin.y + Math.sin(angle) * length * density,
        };
        shot.flight = { since: now, origin, end, previous: origin, length };
        shot.element.setAttribute("transform", `translate(${handX} ${reach.y}) rotate(${(angle * 180) / Math.PI})`);
        shot.element.setAttribute("data-volley-fired", "");
    }
    fly(shot, flight, now, cursor) {
        const t = clamp((now - flight.since) / flightTime, 0, 1);
        const here = mixture(flight.origin, flight.end, t);
        const hit = t > 0.04 && touches(cursor, flight.previous, here);
        if (t === 1 || hit) {
            shot.element.setAttribute("data-shot-spent", "");
            if (hit)
                this.glowUntil = now + cursorGlowTime;
            return;
        }
        flight.previous = here;
        shot.element.style.setProperty("--shot-travel", `${flight.length * t}px`);
        shot.element.style.setProperty("--shot-alpha", String(Math.min(1, t * 8, (1 - t) * 5)));
    }
    updateCursorGlow(now, cursor) {
        const lit = now < this.glowUntil;
        this.stage.toggleAttribute("data-furnace-cursor-lit", lit);
        if (lit) {
            const { left, top } = this.stage.getBoundingClientRect();
            this.stage.style.setProperty("--cursor-fire-x", `${cursor.x - left}px`);
            this.stage.style.setProperty("--cursor-fire-y", `${cursor.y - top}px`);
        }
    }
}

// ReelFurnace public-furnace-motion port.
const moods = ["idle", "sitting", "thinking", "delighted", "curious", "sleepy", "angry"];
function pointer(event) {
    return { x: event.clientX, y: event.clientY };
}
class FurnaceMotion {
    stage;
    button;
    listeners = new AbortController();
    reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    layout;
    volley;
    position = home;
    cursor = home;
    motion = "idle";
    frame = 0;
    wait = 0;
    reaction = 0;
    drag = null;
    hovering = false;
    viewportWidth = window.innerWidth;
    suppressClick = false;
    constructor(stage, button) {
        this.stage = stage;
        this.button = button;
        this.layout = measure(stage, button);
        this.volley = new FurnaceVolley(button, stage);
        const options = { signal: this.listeners.signal };
        button.addEventListener("pointerdown", this.grab, options);
        button.addEventListener("pointermove", this.move, options);
        button.addEventListener("pointerup", this.release, options);
        button.addEventListener("pointercancel", this.cancel, options);
        button.addEventListener("lostpointercapture", this.cancel, options);
        button.addEventListener("pointerenter", this.hover, options);
        button.addEventListener("pointerleave", this.leave, options);
        button.addEventListener("click", this.stoke, options);
        button.addEventListener("focus", this.focus, options);
        button.addEventListener("blur", this.resume, options);
        window.addEventListener("pointermove", this.trackPointer, { ...options, passive: true });
        window.addEventListener("resize", this.onResize, options);
        window.visualViewport?.addEventListener("resize", this.onResize, options);
        const passive = { ...options, passive: true };
        window.addEventListener("touchmove", this.pauseRoaming, passive);
        window.addEventListener("wheel", this.pauseRoaming, passive);
        window.addEventListener("scroll", this.onScroll, passive);
        document.addEventListener("visibilitychange", this.reset, options);
        this.reduced.addEventListener("change", this.reset, options);
        const { left, right, top, bottom } = this.layout.bounds;
        const saved = {
            x: clamp(Number.parseFloat(button.style.getPropertyValue("--furnace-x")) || 0, left, right),
            y: clamp(Number.parseFloat(button.style.getPropertyValue("--furnace-y")) || 0, top, bottom),
        };
        this.setMood("idle");
        this.setPosition(clear(this.layout, saved) ? saved : floorNear(this.layout, saved.x));
        this.schedule(1_350);
    }
    destroy() {
        this.listeners.abort();
        this.stop();
        this.clearDrag();
    }
    setPosition(position) {
        this.position = position;
        this.button.style.setProperty("--furnace-x", `${position.x}px`);
        this.button.style.setProperty("--furnace-y", `${position.y}px`);
        // Leave the art visible, but let clicks through when a control moves under it.
        this.button.toggleAttribute("data-mascot-covered", !this.drag && !clear(this.layout, position));
        this.button.toggleAttribute("data-mascot-hearth", Math.abs(position.x) < 5 && position.y === 0);
    }
    setMotion(motion) {
        if (motion === this.motion)
            return;
        if (this.motion === "walking") {
            this.button.style.removeProperty("--furnace-left-step");
            this.button.style.removeProperty("--furnace-right-step");
        }
        if (this.motion === "thrown")
            this.button.style.removeProperty("--furnace-tumble");
        this.motion = motion;
        this.button.dataset.mascotMotion = motion;
    }
    setMood(mood) {
        this.volley.stop();
        this.button.removeAttribute("data-mascot-volley");
        this.button.dataset.mascotMood = mood;
    }
    stop() {
        window.clearTimeout(this.wait);
        window.clearTimeout(this.reaction);
        window.cancelAnimationFrame(this.frame);
        this.reaction = 0;
        this.volley.stop();
        this.button.removeAttribute("data-mascot-volley");
        this.setMotion("idle");
    }
    trackPointer = (event) => {
        if (event.isPrimary &&
            (this.motion === "thrown" || this.button.hasAttribute("data-mascot-burst"))) {
            this.cursor = pointer(event);
        }
    };
    clearDrag() {
        const drag = this.drag;
        this.drag = null;
        if (drag && this.button.hasPointerCapture(drag.id))
            this.button.releasePointerCapture(drag.id);
    }
    reset = () => {
        this.stop();
        this.clearDrag();
        this.hovering = false;
        this.layout = measure(this.stage, this.button);
        this.setMood("idle");
        this.setPosition(floorNear(this.layout, 0));
        this.schedule(1_300);
    };
    refresh() {
        const before = this.layout.anchor;
        this.layout = measure(this.stage, this.button);
        const { anchor, bounds } = this.layout;
        this.setPosition({
            x: clamp(this.position.x + before.x - anchor.x, bounds.left, bounds.right),
            y: clamp(this.position.y + before.y - anchor.y, bounds.top, bounds.bottom),
        });
    }
    onScroll = () => {
        this.pauseRoaming();
        this.refresh();
    };
    pauseRoaming = () => {
        if (this.motion === "walking") {
            window.cancelAnimationFrame(this.frame);
            this.setMotion("idle");
        }
        if (this.motion === "idle" && !this.reaction)
            this.schedule(1_000);
    };
    onResize = () => {
        const width = window.innerWidth;
        if (width !== this.viewportWidth) {
            this.viewportWidth = width;
            this.reset();
            return;
        }
        // A mobile address-bar transition can send resize during a swipe.
        // Keep the last screen point instead of treating it as a fresh layout.
        this.pauseRoaming();
        this.refresh();
    };
    canRoam() {
        return (!this.reduced.matches &&
            !document.hidden &&
            !this.hovering &&
            !this.drag &&
            !this.button.matches(":focus-visible"));
    }
    schedule(delay) {
        window.clearTimeout(this.wait);
        if (this.canRoam())
            this.wait = window.setTimeout(this.roam, delay);
    }
    resume = () => {
        if (this.motion === "idle" && !this.reaction)
            this.schedule(1_100);
    };
    hover = (event) => {
        if (event.pointerType !== "mouse")
            return;
        this.hovering = true;
        if (this.motion === "walking")
            this.stop();
    };
    leave = (event) => {
        if (event.pointerType !== "mouse")
            return;
        this.hovering = false;
        this.resume();
    };
    focus = () => {
        if (this.button.matches(":focus-visible") && this.motion === "walking")
            this.stop();
    };
    roam = () => {
        if (!this.canRoam())
            return;
        this.refresh();
        const next = roamingTarget(this.layout, this.position);
        if (next) {
            this.setMood("idle");
            this.walk(next);
        }
        else {
            this.rest();
        }
    };
    rest() {
        this.setMotion("idle");
        const atHearth = this.button.hasAttribute("data-mascot-hearth");
        const mood = atHearth && Math.random() < 0.6 ? "sitting" : moods[Math.floor(Math.random() * moods.length)];
        this.setMood(mood ?? "idle");
        if (this.canRoam() && Math.random() > 0.84) {
            const { left, right } = this.layout.bounds;
            this.button.dataset.mascotVolley = this.position.x > (left + right) / 2 ? "left" : "right";
        }
        this.schedule(720 + Math.random() * 380);
    }
    walk(target) {
        const from = this.position;
        const since = performance.now();
        const duration = clamp(distance(from, target) * 9, 520, 3_100);
        this.setMotion("walking");
        let leavingOverlap = !clear(this.layout, from);
        const animate = (now) => {
            const t = clamp((now - since) / duration, 0, 1);
            const next = interpolate(from, target, t * t * (3 - 2 * t));
            if (clear(this.layout, next)) {
                leavingOverlap = false;
            }
            else if (!leavingOverlap) {
                this.rest();
                return;
            }
            this.setPosition(next);
            if (t < 1) {
                this.stride(now - since, t);
                this.frame = requestAnimationFrame(animate);
            }
            else {
                this.rest();
            }
        };
        this.frame = requestAnimationFrame(animate);
    }
    stride(elapsed, progress) {
        const tuck = Math.min(1, progress * 10, (1 - progress) * 10);
        const phase = Math.sin((elapsed * Math.PI) / 320);
        this.button.style.setProperty("--furnace-left-step", String(Math.max(0, phase) * tuck));
        this.button.style.setProperty("--furnace-right-step", String(Math.max(0, -phase) * tuck));
    }
    grab = (event) => {
        if (event.button !== 0 || this.drag || !event.isPrimary)
            return;
        const at = pointer(event);
        this.stop();
        this.setMood("angry");
        this.suppressClick = false;
        this.drag = {
            id: event.pointerId,
            start: at,
            origin: this.position,
            previous: at,
            time: event.timeStamp,
            velocity: home,
            moved: false,
        };
        this.button.setPointerCapture(event.pointerId);
    };
    move = (event) => {
        const drag = this.drag;
        if (!drag || drag.id !== event.pointerId)
            return;
        const at = pointer(event);
        const dx = at.x - drag.start.x;
        const dy = at.y - drag.start.y;
        if (!drag.moved && Math.hypot(dx, dy) < 6)
            return;
        const { bounds } = this.layout;
        const elapsed = Math.max(8, event.timeStamp - drag.time);
        drag.moved = true;
        drag.velocity = {
            x: clamp((at.x - drag.previous.x) / elapsed, -1.6, 1.6),
            y: clamp((at.y - drag.previous.y) / elapsed, -1.6, 1.6),
        };
        drag.previous = at;
        drag.time = event.timeStamp;
        this.setMotion("dragging");
        this.setPosition({
            x: clamp(drag.origin.x + dx, bounds.left, bounds.right),
            y: clamp(drag.origin.y + dy, bounds.top, bounds.bottom),
        });
    };
    release = (event) => {
        const drag = this.drag;
        if (!drag || drag.id !== event.pointerId)
            return;
        this.drag = null;
        this.suppressClick = drag.moved;
        if (!drag.moved) {
            this.react("angry", 1_100);
            return;
        }
        if (this.reduced.matches) {
            this.land("angry");
            return;
        }
        this.cursor = pointer(event);
        const recent = event.timeStamp - drag.time < 95;
        this.throwMascot(recent ? drag.velocity : home);
    };
    cancel = (event) => {
        if (this.drag?.id !== event.pointerId)
            return;
        this.suppressClick = this.drag.moved;
        this.clearDrag();
        this.land("idle");
    };
    land(mood, throwsFire = false) {
        this.setMotion("idle");
        this.refresh();
        this.setPosition(floorNear(this.layout, this.position.x));
        this.react(mood, throwsFire ? 3_650 : 1_350);
        if (throwsFire && !this.reduced.matches) {
            this.volley.start(() => this.cursor);
        }
    }
    throwMascot(velocity) {
        const start = performance.now();
        let previous = start;
        let { x: vx, y: vy } = velocity;
        this.setMotion("thrown");
        const roll = vx > 0 ? 19 : -19;
        const animate = (now) => {
            const { left, right, top, bottom } = this.layout.bounds;
            const dt = clamp(now - previous, 0, 36);
            previous = now;
            const tumble = Math.sin(Math.PI * clamp((now - start) / 520, 0, 1)) * roll;
            this.button.style.setProperty("--furnace-tumble", `${tumble}deg`);
            vy += dt * 0.006;
            const x = this.position.x + vx * dt;
            const y = this.position.y + vy * dt;
            this.setPosition({ x: clamp(x, left, right), y: clamp(y, top, bottom) });
            if (x < left || x > right)
                vx *= -0.48;
            if (y < top || y > bottom)
                vy *= -0.42;
            vx *= 0.997 ** dt;
            if (now - start < 980 && (now - start < 320 || y < bottom || Math.abs(vy) > 0.23)) {
                this.frame = requestAnimationFrame(animate);
            }
            else {
                this.land("angry", true);
            }
        };
        this.frame = requestAnimationFrame(animate);
    }
    stoke = (event) => {
        if (event.detail !== 0 && this.suppressClick) {
            this.suppressClick = false;
            return;
        }
        this.stop();
        this.react("angry", 1_100);
    };
    react(mood, duration) {
        window.clearTimeout(this.reaction);
        this.setMood(mood);
        this.reaction = window.setTimeout(() => {
            this.reaction = 0;
            this.setMood("idle");
            this.schedule(1_200);
        }, duration);
    }
}
function mountFurnaceMascot(stage, button) {
    const motion = new FurnaceMotion(stage, button);
    return () => motion.destroy();
}

const stage = document.querySelector("[data-furnace-stage]");
const mascot = document.querySelector("[data-furnace-mascot]");
const toggle = document.querySelector("#mascot-toggle");
const mascotPreference = "reelfurnace.home-mascot-hidden";
let cleanup = null;
function showMascot(visible) {
  if (visible && !cleanup) cleanup = mountFurnaceMascot(stage, mascot);
  if (!visible && cleanup) { cleanup(); cleanup = null; }
  stage.dataset.powered = String(visible);
  stage.inert = !visible;
  if (visible) stage.removeAttribute("aria-hidden");
  else stage.setAttribute("aria-hidden","true");
  toggle.setAttribute("aria-pressed",String(visible));
  const label=visible?"Hide furnace mascot":"Show furnace mascot";
  toggle.title=label;
  toggle.setAttribute("aria-label",label);
}
if (stage && mascot && toggle) {
  let visible = true;
  try { visible = localStorage.getItem(mascotPreference) !== "true"; } catch {}
  showMascot(visible);
  toggle.addEventListener("click", () => {
    visible = !visible;
    showMascot(visible);
    try { localStorage.setItem(mascotPreference,String(!visible)); } catch {}
  });
}

const header=document.querySelector(".topbar");
const backToTop=document.querySelector(".back-to-top");
const homeStart=document.getElementById("top");
function updateScrollUI() {
    header.toggleAttribute("data-glass",scrollY>24);
    if (!backToTop) return;
    const hidden=scrollY<144;
    if (hidden&&document.activeElement===backToTop) homeStart?.focus({preventScroll:true});
    if (backToTop.hidden!==hidden) backToTop.hidden=hidden;
}
if (backToTop&&homeStart) {
    backToTop.setAttribute("data-floating","");
    backToTop.addEventListener("click",event=>{
        if (event.button===0&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&!event.shiftKey)
            homeStart.focus({preventScroll:true});
    });
}
updateScrollUI();
window.addEventListener("scroll",updateScrollUI,{passive:true});
window.addEventListener("pageshow",updateScrollUI);

// Full-bleed embers, with an idle frame for reduced motion / offscreen.
const canvas=document.querySelector("#embers");
const context=canvas?.getContext("2d");
const pauseButton=document.querySelector("#pause-embers");
const reduce=matchMedia("(prefers-reduced-motion: reduce)");
const hero=document.querySelector(".hero");
if (!context || !hero) {
  if (pauseButton) pauseButton.hidden=true;
  return;
}
const particles=Array.from({length:68},()=>{
  return {x:Math.random(),y:Math.random(),size:Math.random()*2+.6,drift:Math.random()*.13+.04,light:Math.random()};
});
let width=0,height=0,frame=0,paused=false,inView=true;
let x=0,y=0,wantX=0,wantY=0;
function draw(time) {
  frame=0;
  const motion=!paused&&!reduce.matches&&inView&&!document.hidden;
  context.clearRect(0,0,width,height);
  context.lineWidth=1;
  x=motion?x+(wantX-x)*.045:0;
  y=motion?y+(wantY-y)*.045:0;
  const elapsed=motion?time/1000:0, scroll=motion?Math.min(scrollY,height)*.06:0;
  const ring=Math.min(width,height)*.48;
  for (let i=0;i<5;i++) {
    context.beginPath();
    context.strokeStyle=i%2?"#d45b3638":"#ff9b693e";
    const rx=Math.max(4,ring-(i*ring*.1));
    context.ellipse(width*(.49+i*.016)+x*.6,height*(.53+i*.026)+y*.45-scroll,rx,rx*.67,(-.38+i*.075),0,Math.PI*2);
    context.stroke();
  }
  for (const p of particles) {
    const dx=Math.sin(elapsed*p.drift*13+p.y*10)*13,dy=((p.y*height-elapsed*p.drift*110)%(height+10)+height+10)%(height+10);
    const px=p.x*width+x*(.4+p.drift)+dx;
    context.beginPath();
    context.fillStyle=p.light>.43?"#ff9a68":"#ee672c";
    context.globalAlpha=.16+p.light*.5;
    context.arc(px,dy+y*.43-scroll*.25,p.size,0,Math.PI*2);
    context.fill();
  }
  context.globalAlpha=1;
  if (motion) frame=requestAnimationFrame(draw);
}
function updateMotion() {
  cancelAnimationFrame(frame);
  frame=0;
  pauseButton.hidden=reduce.matches;
  pauseButton.textContent=paused?"Play animation":"Pause animation";
  draw(performance.now());
}
function resize() {
  const dpi=Math.min(devicePixelRatio||1,2);
  width=canvas.clientWidth;height=canvas.clientHeight;
  canvas.width=Math.max(1,Math.round(width*dpi));canvas.height=Math.max(1,Math.round(height*dpi));
  context.setTransform(dpi,0,0,dpi,0,0);
  updateMotion();
}
hero.addEventListener("pointermove",event=>{
  const rect=hero.getBoundingClientRect();
  wantX=(event.clientX-rect.left-width/2)*.12;
  wantY=(event.clientY-rect.top-height/2)*.12;
},{passive:true});
hero.addEventListener("pointerleave",()=>{ wantX=0;wantY=0; });
pauseButton.addEventListener("click",()=>{paused=!paused;updateMotion();});
reduce.addEventListener("change",updateMotion);
document.addEventListener("visibilitychange",updateMotion);
if ("IntersectionObserver" in window) new IntersectionObserver(entries=>{
  inView=entries[0].isIntersecting; updateMotion();
}).observe(hero);
if ("ResizeObserver" in window) new ResizeObserver(resize).observe(hero);
else window.addEventListener("resize",resize);
resize();
})();
