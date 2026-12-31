package example;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

// The maintenance branch has a one-argument overload absent upstream.
public class FocusTest {
    @Test void oldDefaultOrigin() { assertEquals(7, Window.length(7)); }
}
