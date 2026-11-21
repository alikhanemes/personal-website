(() => {
  'use strict';

  const countLabel = (count) => `${count.toLocaleString()} ${count === 1 ? 'upvote' : 'upvotes'}`;

  document.querySelectorAll('[data-upvote]').forEach((control) => {
    const buttons = {
      upvote: control.querySelector('.upvote-button'),
      downvote: control.querySelector('.downvote-button'),
    };
    const count = control.querySelector('[data-upvote-count]');
    const status = control.querySelector('[data-upvote-status]');
    let upvoted = buttons.upvote.getAttribute('aria-pressed') === 'true';
    let downvoted = buttons.downvote.getAttribute('aria-pressed') === 'true';
    let saving = false;

    async function saveVote(kind) {
      if (saving) return;
      const isUpvote = kind === 'upvote';
      const nextSelected = !(isUpvote ? upvoted : downvoted);
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 12000);
      saving = true;
      for (const button of Object.values(buttons)) button.disabled = true;
      buttons[kind].setAttribute('aria-busy', 'true');
      status.textContent = '';
      status.classList.remove('is-error');

      try {
        const response = await fetch(isUpvote ? control.dataset.upvoteUrl : control.dataset.downvoteUrl, {
          method: 'PUT',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(isUpvote ? { upvoted: nextSelected } : { downvoted: nextSelected }),
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Vote could not be saved.');
        const result = await response.json();
        if (!Number.isSafeInteger(result.upvotes) || result.upvotes < 0 || typeof result.upvoted !== 'boolean' || typeof result.downvoted !== 'boolean' || (result.upvoted && result.downvoted)) {
          throw new Error('Unexpected vote response.');
        }
        upvoted = result.upvoted;
        downvoted = result.downvoted;
        count.textContent = result.upvotes.toLocaleString();
        buttons.upvote.setAttribute('aria-pressed', String(upvoted));
        buttons.upvote.setAttribute('aria-label', `${upvoted ? 'Remove your upvote' : 'Upvote this article'} · ${countLabel(result.upvotes)}`);
        buttons.downvote.setAttribute('aria-pressed', String(downvoted));
        buttons.downvote.setAttribute('aria-label', downvoted ? 'Remove your downvote' : 'Downvote this article');
        status.textContent = '';
      } catch {
        status.textContent = `Couldn’t save your ${kind}. Tap the ${isUpvote ? 'up' : 'down'} arrow to try again.`;
        status.classList.add('is-error');
      } finally {
        clearTimeout(timeout);
        saving = false;
        for (const button of Object.values(buttons)) button.disabled = false;
        buttons[kind].removeAttribute('aria-busy');
      }
    }

    for (const [kind, button] of Object.entries(buttons)) {
      button.disabled = false;
      button.addEventListener('click', () => saveVote(kind));
    }
  });
})();
