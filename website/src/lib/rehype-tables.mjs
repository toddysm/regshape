/** Give rendered Markdown tables labelled, keyboard-focusable scroll containers. */

import { SKIP, visit } from 'unist-util-visit';

/**
 * Create the table-wrapper transformer.
 * @returns {import('unified').Transformer<import('hast').Root>} HTML transformer.
 */
export default function rehypeTables() {
  /**
   * Wrap each table once, preserving its contents and document order.
   * @param {import('hast').Root} tree Rendered Markdown HTML tree.
   * @returns {void}
   */
  function wrapTables(tree) {
    let tableNumber = 0;

    visit(tree, 'element', (node, index, parent) => {
      if (node.tagName !== 'table' || index === undefined || !parent) return;

      tableNumber += 1;
      parent.children[index] = {
        type: 'element',
        tagName: 'div',
        properties: {
          className: ['table-scroll'],
          tabIndex: 0,
          role: 'region',
          ariaLabel: `Scrollable table ${tableNumber}`,
        },
        children: [node],
      };

      return [SKIP, index + 1];
    });
  }

  return wrapTables;
}
