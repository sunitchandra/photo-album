import { useRef, useState } from 'react';
import type { PointerEvent } from 'react';

type Point = { x: number; y: number };
type Transform = { scale: number; x: number; y: number };
const distance = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y);
const midpoint = (a: Point, b: Point): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

export default function PhotoStage({ src, alt, onSwipe }: { src: string; alt: string; onSwipe: (direction: 'previous' | 'next') => void }) {
    const stage = useRef<HTMLDivElement>(null), image = useRef<HTMLImageElement>(null);
    const points = useRef(new Map<number, Point>()), transform = useRef<Transform>({ scale: 1, x: 0, y: 0 });
    const gesture = useRef({ startX: 0, startY: 0, moved: false, multiple: false });
    const lastTap = useRef<{ time: number; point: Point } | null>(null);
    const lastTouch = useRef(0);
    const [display, setDisplay] = useState(transform.current);

    function update(next: Transform) {
        const box = stage.current, img = image.current;
        if (!box || !img) return;
        const scale = Math.max(1, Math.min(5, next.scale));
        const limitX = Math.max(0, (img.clientWidth * scale - box.clientWidth) / 2);
        const limitY = Math.max(0, (img.clientHeight * scale - box.clientHeight) / 2);
        const value = { scale, x: Math.max(-limitX, Math.min(limitX, next.x)), y: Math.max(-limitY, Math.min(limitY, next.y)) };
        transform.current = value; setDisplay(value);
    }
    function zoomAt(point: Point, scale: number) {
        const rect = stage.current?.getBoundingClientRect(); if (!rect) return;
        const center = { x: point.x - rect.left - rect.width / 2, y: point.y - rect.top - rect.height / 2 };
        const old = transform.current, target = Math.max(1, Math.min(5, scale)), ratio = target / old.scale;
        update({ scale: target, x: center.x - (center.x - old.x) * ratio, y: center.y - (center.y - old.y) * ratio });
    }
    function down(e: PointerEvent<HTMLDivElement>) {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        if (e.pointerType !== 'mouse') lastTouch.current = Date.now();
        e.currentTarget.setPointerCapture(e.pointerId);
        points.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
        if (points.current.size === 1) gesture.current = { startX: e.clientX, startY: e.clientY, moved: false, multiple: false };
        else { gesture.current.multiple = true; lastTap.current = null }
    }
    function move(e: PointerEvent<HTMLDivElement>) {
        const oldPoint = points.current.get(e.pointerId); if (!oldPoint) return;
        const before = [...points.current.values()];
        const next = { x: e.clientX, y: e.clientY }; points.current.set(e.pointerId, next);
        const after = [...points.current.values()];
        if (Math.hypot(e.clientX - gesture.current.startX, e.clientY - gesture.current.startY) > 8) gesture.current.moved = true;
        if (after.length >= 2) {
            const previousDistance = distance(before[0], before[1]); if (!previousDistance) return;
            const oldCenter = midpoint(before[0], before[1]), newCenter = midpoint(after[0], after[1]);
            const rect = stage.current!.getBoundingClientRect(), old = transform.current;
            const target = Math.max(1, Math.min(5, old.scale * distance(after[0], after[1]) / previousDistance));
            const ratio = target / old.scale;
            const cx = oldCenter.x - rect.left - rect.width / 2, cy = oldCenter.y - rect.top - rect.height / 2;
            update({ scale: target, x: cx - (cx - old.x) * ratio + newCenter.x - oldCenter.x, y: cy - (cy - old.y) * ratio + newCenter.y - oldCenter.y });
        } else if (transform.current.scale > 1) update({ ...transform.current, x: transform.current.x + next.x - oldPoint.x, y: transform.current.y + next.y - oldPoint.y });
    }
    function end(e: PointerEvent<HTMLDivElement>, cancelled = false) {
        if (!points.current.has(e.pointerId)) return;
        points.current.delete(e.pointerId);
        if (cancelled) { gesture.current.multiple = true; lastTap.current = null; return }
        if (points.current.size) return;
        const g = gesture.current, dx = e.clientX - g.startX, dy = e.clientY - g.startY;
        if (!g.multiple && transform.current.scale === 1 && Math.abs(dx) > 70 && Math.abs(dx) > Math.abs(dy) * 1.2) { lastTap.current = null; onSwipe(dx < 0 ? 'next' : 'previous'); return }
        if (e.pointerType !== 'mouse' && !g.multiple && !g.moved) {
            const point = { x: e.clientX, y: e.clientY }, now = Date.now(), previous = lastTap.current;
            if (previous && now - previous.time < 350 && distance(previous.point, point) < 35) { zoomAt(point, transform.current.scale > 1 ? 1 : 2.5); lastTap.current = null }
            else lastTap.current = { time: now, point };
        }
    }
    return <div ref={stage} className="photo-stage photo-gesture" onPointerDown={down} onPointerMove={move} onPointerUp={e => end(e)} onPointerCancel={e => end(e, true)} onDoubleClick={e => { if (Date.now() - lastTouch.current > 700) zoomAt({ x: e.clientX, y: e.clientY }, transform.current.scale > 1 ? 1 : 2.5) }}>
        <img ref={image} src={src} alt={alt} draggable={false} style={{ transform: `translate(${display.x}px, ${display.y}px) scale(${display.scale})` }} />
    </div>;
}
