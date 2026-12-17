// U-WEB-task-page-parts (WM-08): the focus rule the parts of the task page share - a control takes the focus back only
// where the focus is lost (on the body) or inside the part, never from a place the person moved it to.
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { focusBack } from '../../../src/ui/screens/task/work/parts';

afterEach(cleanup);

describe('the focus after an answer', () => {
  it('goes back to the control where it is lost or inside the part, and stays where the person moved it', () => {
    render(
      <div data-testid="root">
        <button type="button" data-testid="control">
          control
        </button>
        <input data-testid="inside" />
        <input data-testid="elsewhere" />
      </div>,
    );
    const control = screen.getByTestId('control');
    const root = screen.getByTestId('root');
    // lost: on the body
    focusBack(control);
    expect(control).toHaveFocus();
    // inside the part
    screen.getByTestId('inside').focus();
    focusBack(control, root);
    expect(control).toHaveFocus();
    // elsewhere, without a part: stays
    screen.getByTestId('elsewhere').focus();
    focusBack(control);
    expect(screen.getByTestId('elsewhere')).toHaveFocus();
    // no control mounted: nothing happens
    (document.activeElement as HTMLElement).blur();
    focusBack(null);
    expect(document.activeElement).toBe(document.body);
  });
});
