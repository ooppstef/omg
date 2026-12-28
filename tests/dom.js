class Element {
  constructor() {
    this.classList = { toggle() {} };
    this.children = [];
    this.style = {};
    this.selectors = new Map();
    this.events = {};
    this.dataset = {};
    this.value = "";
    this.disabled = false;
    this.textContent = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  removeAttribute() {}
  remove() {}
  close() { this.open = false; }
  showModal() { this.open = true; }
  addEventListener(type, callback) { this.events[type] = callback; }
  querySelector(selector) {
    if (!this.selectors.has(selector)) this.selectors.set(selector, new Element());
    return this.selectors.get(selector);
  }
  querySelectorAll(selector) {
    return this.children.flatMap((child) => [
      ...(selector === `.${child.className}` ? [child] : []),
      ...child.querySelectorAll(selector),
    ]);
  }
  fire(type) { return (this.events[type] || this["on" + type])({ preventDefault() {} }); }
}

module.exports = { Element };
