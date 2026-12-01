// Выполняет Python (Pyodide) в отдельном потоке изолированного фрейма.
// Доступа к API сайта здесь нет: его запрещает CSP страницы /sandbox/python.
import { loadPyodide } from "../vendor/pyodide/pyodide.mjs";

const MAX_OUTPUT_BYTES = 100000;
const RUNNER = `
import io, sys, traceback

def run_solution(code, data):
    sys.stdin = io.TextIOWrapper(io.BytesIO(data.encode('utf-8')), encoding='utf-8')
    try:
        exec(compile(code, 'solution.py', 'exec'), {'__name__': '__main__'})
    except SystemExit as error:
        if error.code not in (None, 0):
            return f'Программа завершилась с кодом {error.code}'
    except BaseException as error:
        trace = error.__traceback__.tb_next
        return ''.join(traceback.format_exception(type(error), error, trace))
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
    return ''

run_solution
`;

const pyodide = await loadPyodide({ indexURL: new URL("../vendor/pyodide/", import.meta.url).href });
const runSolution = pyodide.runPython(RUNNER, { globals: pyodide.toPy({}) });

function createOutput() {
  const decoder = new TextDecoder();
  const output = { text: "", size: 0, isCut: false };
  output.write = function (bytes) {
    const rest = Math.max(MAX_OUTPUT_BYTES - output.size, 0);
    output.text += decoder.decode(bytes.subarray(0, rest), { stream: true });
    output.size += bytes.length;
    output.isCut = output.size > MAX_OUTPUT_BYTES;
    return bytes.length;
  };
  return output;
}

self.onmessage = function (event) {
  const output = createOutput();
  const errors = createOutput();
  const lines = event.data.input.split("\n");
  pyodide.setStdin({ stdin: function () { return lines.length ? lines.shift() : null; } });
  pyodide.setStdout({ write: output.write });
  pyodide.setStderr({ write: errors.write });
  const result = { type: "result", id: event.data.id, error: "", isBroken: false };
  try {
    result.error = runSolution(event.data.code, event.data.input);
  } catch (error) {
    // после такой ошибки интерпретатор продолжать не может: фрейм запустит его заново
    result.error = "Интерпретатор остановлен: " + String(error.message || error).slice(0, 500);
    result.isBroken = true;
  }
  result.output = output.text + (output.isCut ? "\n… вывод обрезан" : "");
  result.error = errors.text + result.error;
  self.postMessage(result);
};
self.postMessage({ type: "ready" });
