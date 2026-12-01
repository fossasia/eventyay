import { Node, mergeAttributes } from '@tiptap/core'
import { getRichTextExtensions } from './richtext.js'
import { PlaceholderVariable } from '../extensions/placeholder-variable.js'

const EmailImage = Node.create({
  name: 'emailImage',
  inline: true,
  group: 'inline',
  atom: true,
  addAttributes() {
    return {
      src: { default: null },
      alt: { default: null },
      width: { default: null },
      height: { default: null },
    }
  },
  parseHTML() {
    return [{ tag: 'img[src]' }]
  },
  renderHTML({ HTMLAttributes }) {
    return ['img', mergeAttributes(HTMLAttributes)]
  },
})

/**
 * Returns Tiptap extensions for the email body editor profile.
 * Extends the richtext profile with placeholder variable insertion.
 */
export function getEmailExtensions() {
  return [
    ...getRichTextExtensions(),
    PlaceholderVariable,
    EmailImage,
  ]
}
