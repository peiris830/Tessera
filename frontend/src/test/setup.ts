// Adds DOM matchers such as expect(element).toBeInTheDocument() to Vitest.
import '@testing-library/jest-dom/vitest'
import { notifications } from '@mantine/notifications'

// Mantine keeps notifications in a module-level store; without this, a toast from one test
// (e.g. "Changes saved") is still on screen in the next.
afterEach(() => notifications.clean())

// jsdom lacks a few browser APIs that Mantine uses (media queries, element resizing).
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string) => ({
    matches: query.includes('min-width'), // behave like a wide desktop screen
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }),
})

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver
window.HTMLElement.prototype.scrollIntoView = () => {}
// Mantine's auto-growing Textarea re-measures when web fonts load.
Object.defineProperty(document, 'fonts', {
  value: { addEventListener: () => {}, removeEventListener: () => {} },
})
