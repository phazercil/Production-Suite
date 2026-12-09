// Maintenance › Work orders and Board. The server decides everything; this only moves the highlight to the work order
// picked, and on the Board turns dropping a card in a column into the same status form a person would submit.
(function () {
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('[data-wo-pick]');
    if (!a) return;
    document.querySelectorAll('.wo-row.sel').forEach(function (r) { r.classList.remove('sel'); });
    a.closest('tr').classList.add('sel');
  });
  var board = document.querySelector('[data-board]');
  if (!board) return;
  var dragging = null;
  board.addEventListener('dragstart', function (e) {
    dragging = e.target.closest('[data-card]');
    if (dragging) { e.dataTransfer.setData('text/plain', dragging.dataset.card); dragging.classList.add('dragging'); }
  });
  board.addEventListener('dragend', function () { if (dragging) dragging.classList.remove('dragging'); dragging = null; });
  board.querySelectorAll('[data-col]').forEach(function (col) {
    col.addEventListener('dragover', function (e) { e.preventDefault(); col.classList.add('over'); });
    col.addEventListener('dragleave', function () { col.classList.remove('over'); });
    col.addEventListener('drop', function (e) {
      e.preventDefault(); col.classList.remove('over');
      var id = e.dataTransfer.getData('text/plain');
      if (!id || !dragging || dragging.closest('[data-col]') === col) return;
      var f = document.getElementById('board-move');
      f.elements.id.value = id; f.elements.status.value = col.dataset.col;
      f.submit();
    });
  });
})();
