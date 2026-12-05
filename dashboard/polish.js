'use strict';
// A quiet port of the requested interaction-kit press feedback: immediate state,
// 90ms visible minimum, no activation delay, no decorative idle animation.
const presses = new WeakMap();
function pressControl(event) {
  const button = event.target.closest('button');
  if (!button || button.disabled) return;
  presses.set(button, performance.now());
  button.dataset.pressed = 'true';
}
function releaseControls() {
  for (const button of document.querySelectorAll('button[data-pressed=true]')) {
    const remaining = Math.max(0, 90 - (performance.now() - (presses.get(button) || 0)));
    setTimeout(() => { delete button.dataset.pressed; }, remaining);
  }
}
document.addEventListener('pointerdown', pressControl);
document.addEventListener('pointerup', releaseControls);
document.addEventListener('pointercancel', releaseControls);
document.addEventListener('keydown', event => { if (['Enter',' '].includes(event.key)) pressControl(event); });
document.addEventListener('keyup', releaseControls);
window.addEventListener('blur', releaseControls);
