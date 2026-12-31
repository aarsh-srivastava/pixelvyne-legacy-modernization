-- id: rt-014
-- category: routines
-- title: BOOLEAN local variable
-- why: A BOOLEAN flag set from p_n > 5: 7 gives 'big', 3 gives 'small'.
-- expect function:legacy.size_word: pass
-- test: {"id": "rt-014-a", "object": "function:legacy.size_word", "inputs": {"p_n": 7}, "oracle": {"return": "big"}}
-- test: {"id": "rt-014-b", "object": "function:legacy.size_word", "inputs": {"p_n": 3}, "oracle": {"return": "small"}}
CREATE OR REPLACE FUNCTION size_word(p_n IN NUMBER) RETURN VARCHAR2 IS
  v_big BOOLEAN;
BEGIN
  v_big := p_n > 5;
  IF v_big THEN
    RETURN 'big';
  END IF;
  RETURN 'small';
END size_word;
/
