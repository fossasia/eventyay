import { Node, mergeAttributes } from '@tiptap/core'

/**
 * A non-editable inline node that represents an email template placeholder,
 * e.g. {attendee_name}. Templates serialise as {variable} (single braces, no
 * spaces) for Python's str.format_map(). Queued mail preserves resolved content.
 * Double-brace notation {{ var }} is NOT used because Python format_map treats
 * {{ and }} as escapes for literal braces, not a substitution.
 */
export const PlaceholderVariable = Node.create({
  name: 'placeholderVariable',
  group: 'inline',
  inline: true,
  atom: true,

  addOptions() {
    return { preserveContent: false }
  },

  content() {
    return this.options.preserveContent ? 'inline*' : undefined
  },

  addAttributes() {
    return {
      variable: {
        default: null,
        parseHTML: (element) => element.getAttribute('data-variable'),
        renderHTML: (attributes) => ({ 'data-variable': attributes.variable }),
      },
    }
  },

  parseHTML() {
    return [{ tag: 'span[data-variable]' }]
  },

  renderHTML({ HTMLAttributes }) {
    const attrs = mergeAttributes(HTMLAttributes, {
      class: 'tiptap-placeholder-chip',
      contenteditable: 'false',
    })
    if (this.options.preserveContent) return ['span', attrs, 0]

    // Text content uses single braces so Python format_map() expands it.
    return ['span', attrs, `{${HTMLAttributes['data-variable']}}`]
  },

  renderText({ node }) {
    return this.options.preserveContent ? node.textContent : `{${node.attrs.variable}}`
  },

  addCommands() {
    return {
      insertPlaceholder:
        (variable) =>
        ({ commands }) => {
          return commands.insertContent({
            type: this.name,
            attrs: { variable },
          })
        },
    }
  },
})
