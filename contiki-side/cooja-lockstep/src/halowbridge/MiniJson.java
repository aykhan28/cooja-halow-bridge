package halowbridge;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal JSON codec for broker protocol v2 messages (no JSON library on the Cooja classpath).
 * Values: Map (object), List (array), String, Long (integer), Boolean, null. Floating-point numbers
 * are not supported (unused by the protocol) and throw an error.
 */
public final class MiniJson {
  private final String s;
  private int i;

  private MiniJson(String s) {
    this.s = s;
  }

  public static Object parse(String s) {
    var p = new MiniJson(s);
    Object v = p.value();
    p.ws();
    if (p.i != s.length()) throw p.err("trailing data");
    return v;
  }

  private IllegalArgumentException err(String m) {
    return new IllegalArgumentException("JSON: " + m + " @" + i);
  }

  private void ws() {
    while (i < s.length() && " \t\r\n".indexOf(s.charAt(i)) >= 0) i++;
  }

  private char peek() {
    ws();
    if (i >= s.length()) throw err("unexpected end");
    return s.charAt(i);
  }

  private void expect(char c) {
    if (peek() != c) throw err("expected '" + c + "'");
    i++;
  }

  private Object value() {
    char c = peek();
    if (c == '{') {
      i++;
      var m = new LinkedHashMap<String, Object>();
      if (peek() == '}') { i++; return m; }
      while (true) {
        String k = str();
        expect(':');
        m.put(k, value());
        if (peek() == ',') { i++; continue; }
        expect('}');
        return m;
      }
    }
    if (c == '[') {
      i++;
      var l = new ArrayList<Object>();
      if (peek() == ']') { i++; return l; }
      while (true) {
        l.add(value());
        if (peek() == ',') { i++; continue; }
        expect(']');
        return l;
      }
    }
    if (c == '"') return str();
    if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
    if (s.startsWith("false", i)) { i += 5; return Boolean.FALSE; }
    if (s.startsWith("null", i)) { i += 4; return null; }
    int b = i;
    if (s.charAt(i) == '-') i++;
    while (i < s.length() && Character.isDigit(s.charAt(i))) i++;
    if (b == i || (i < s.length() && ".eE".indexOf(s.charAt(i)) >= 0)) throw err("expected integer");
    return Long.parseLong(s.substring(b, i));
  }

  private String str() {
    expect('"');
    var sb = new StringBuilder();
    while (true) {
      if (i >= s.length()) throw err("unterminated string");
      char c = s.charAt(i++);
      if (c == '"') return sb.toString();
      if (c != '\\') { sb.append(c); continue; }
      char e = s.charAt(i++);
      switch (e) {
        case 'n' -> sb.append('\n');
        case 't' -> sb.append('\t');
        case 'r' -> sb.append('\r');
        case 'b' -> sb.append('\b');
        case 'f' -> sb.append('\f');
        case 'u' -> { sb.append((char) Integer.parseInt(s.substring(i, i + 4), 16)); i += 4; }
        default -> sb.append(e);
      }
    }
  }

  public static String quote(String v) {
    var sb = new StringBuilder("\"");
    for (char c : v.toCharArray()) {
      switch (c) {
        case '"' -> sb.append("\\\"");
        case '\\' -> sb.append("\\\\");
        case '\n' -> sb.append("\\n");
        default -> {
          if (c < 0x20) sb.append(String.format("\\u%04x", (int) c)); else sb.append(c);
        }
      }
    }
    return sb.append('"').toString();
  }

  /** Compact serialization of a parsed value (Map, List, String, Long/Integer, Boolean, null). */
  public static String write(Object v) {
    var sb = new StringBuilder();
    write(sb, v);
    return sb.toString();
  }

  private static void write(StringBuilder sb, Object v) {
    if (v == null) {
      sb.append("null");
    } else if (v instanceof String x) {
      sb.append(quote(x));
    } else if (v instanceof Long || v instanceof Integer || v instanceof Boolean) {
      sb.append(v);
    } else if (v instanceof Map<?, ?> m) {
      sb.append('{');
      boolean first = true;
      for (var e : m.entrySet()) {
        if (!first) sb.append(',');
        first = false;
        sb.append(quote(String.valueOf(e.getKey()))).append(':');
        write(sb, e.getValue());
      }
      sb.append('}');
    } else if (v instanceof List<?> l) {
      sb.append('[');
      for (int k = 0; k < l.size(); k++) {
        if (k > 0) sb.append(',');
        write(sb, l.get(k));
      }
      sb.append(']');
    } else {
      throw new IllegalArgumentException("JSON: unsupported value type " + v.getClass().getSimpleName());
    }
  }

  @SuppressWarnings("unchecked")
  public static Map<String, Object> obj(Object o, String key) {
    Object v = o instanceof Map<?, ?> m ? m.get(key) : null;
    if (!(v instanceof Map)) throw new IllegalArgumentException("protocol: '" + key + "' is not an object");
    return (Map<String, Object>) v;
  }

  public static String str(Map<String, Object> o, String key) {
    if (!(o.get(key) instanceof String v)) throw new IllegalArgumentException("protocol: '" + key + "' is not a string");
    return v;
  }

  public static long num(Map<String, Object> o, String key) {
    if (!(o.get(key) instanceof Long v)) throw new IllegalArgumentException("protocol: '" + key + "' is not an integer");
    return v;
  }

  @SuppressWarnings("unchecked")
  public static List<Object> list(Map<String, Object> o, String key) {
    Object v = o.get(key);
    return v instanceof List ? (List<Object>) v : List.of();
  }

  public static String hex(byte[] b) {
    var sb = new StringBuilder(b.length * 2);
    for (byte x : b) sb.append(Character.forDigit((x >> 4) & 15, 16)).append(Character.forDigit(x & 15, 16));
    return sb.toString();
  }

  public static byte[] unhex(String h) {
    if (h.length() % 2 != 0) throw new IllegalArgumentException("data_hex has odd length");
    byte[] o = new byte[h.length() / 2];
    for (int k = 0; k < o.length; k++) o[k] = (byte) Integer.parseInt(h.substring(2 * k, 2 * k + 2), 16);
    return o;
  }
}
