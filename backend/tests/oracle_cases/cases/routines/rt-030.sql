-- id: rt-030
-- category: routines
-- title: Named-notation call between uploaded functions
-- why: greeting calls join_words with named arguments in the reverse order; Oracle binds by name: join_words(p_last
-- why: => 'Rao', p_first => 'Asha') = 'Asha Rao'.
-- expect function:legacy.join_words: pass
-- expect function:legacy.greeting: pass
-- dep: function:legacy.greeting -> function:legacy.join_words
-- test: {"id": "rt-030-a", "object": "function:legacy.greeting", "inputs": {"p_name": "Asha"}, "oracle": {"return": "Asha Rao"}}
-- test: {"id": "rt-030-b", "object": "function:legacy.join_words", "inputs": {"p_first": "A", "p_last": "B"}, "oracle": {"return": "A B"}}
CREATE OR REPLACE FUNCTION join_words(p_first IN VARCHAR2, p_last IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN p_first || ' ' || p_last;
END join_words;
/
CREATE OR REPLACE FUNCTION greeting(p_name IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN join_words(p_last => 'Rao', p_first => p_name);
END greeting;
/
