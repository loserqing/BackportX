package example;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
public class LegacyTest {
    @Test void oldOverload() { assertEquals(6, Window.length(6)); }
    @Test void normalInterval() { assertEquals(3, Window.length(2, 5)); }
}
