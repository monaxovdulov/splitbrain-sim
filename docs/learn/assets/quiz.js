/* Переиспользуемый компонент активной проверки знаний (retrieval practice) */
(function () {
  window.renderQuiz = function renderQuiz(containerId, lessonId, questions) {
    const root = document.getElementById(containerId);
    if (!root) return;

    const state = {
      answered: 0,
      correct: 0,
      total: questions.length,
    };

    const summary = document.createElement("div");
    summary.className = "quiz-summary";
    summary.textContent = `Пройдено: 0 из ${state.total}. Отвечайте по памяти — так знания закрепляются надолго.`;

    const wrapper = document.createElement("div");
    wrapper.className = "quiz-box";
    wrapper.innerHTML = `<h3 style="margin-top:0">Мини-проверка (retrieval practice)</h3>`;

    questions.forEach((q, qIdx) => {
      const block = document.createElement("div");
      block.className = "quiz-q";

      const prompt = document.createElement("div");
      prompt.className = "quiz-prompt";
      prompt.textContent = `${qIdx + 1}. ${q.prompt}`;
      block.appendChild(prompt);

      const optsWrap = document.createElement("div");
      optsWrap.className = "quiz-options";

      const fb = document.createElement("div");
      fb.className = "quiz-feedback";

      let locked = false;
      const buttons = q.options.map((text, oIdx) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "quiz-opt";
        btn.textContent = text;
        btn.addEventListener("click", () => {
          if (locked) return;
          locked = true;
          state.answered += 1;
          const isRight = oIdx === q.answer;
          if (isRight) {
            state.correct += 1;
            btn.classList.add("correct");
            fb.innerHTML = `<strong>Верно.</strong> ${q.explanation}`;
          } else {
            btn.classList.add("wrong");
            buttons[q.answer].classList.add("correct");
            fb.innerHTML = `<strong>Не совсем.</strong> ${q.explanation}`;
          }
          buttons.forEach((b) => (b.disabled = true));
          fb.classList.add("show");

          if (state.answered === state.total) {
            summary.textContent =
              state.correct === state.total
                ? `Отлично! ${state.correct} из ${state.total} — урок отмечен как пройденный ✓`
                : `Результат: ${state.correct} из ${state.total}. Разберите пояснения выше и вернитесь к вопросам завтра для закрепления.`;
            if (state.correct === state.total && window.SplitBrainProgress) {
              window.SplitBrainProgress.markDone(lessonId);
            }
          } else {
            summary.textContent = `Пройдено: ${state.answered} из ${state.total} (верно: ${state.correct}).`;
          }
        });
        optsWrap.appendChild(btn);
        return btn;
      });

      block.appendChild(optsWrap);
      block.appendChild(fb);
      wrapper.appendChild(block);
    });

    wrapper.appendChild(summary);
    root.appendChild(wrapper);
  };
})();
