import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/** Resolve simple inherited test methods from the actual JUnit classes, without invoking them. */
public final class InheritedTests {
    static String declaration(Path root, String key) throws ReflectiveOperationException, java.io.IOException {
        String[] parts = key.split("#");
        Class<?> owner = Class.forName(parts[0], false, InheritedTests.class.getClassLoader());
        List<String> chain = new ArrayList<>();
        boolean samePackage = true;
        for (Class<?> c = owner; c != null && c != Object.class; c = c.getSuperclass()) {
            // No fallback to a same-named test fixture in an external archive.
            var source = c.getProtectionDomain().getCodeSource();
            if (source == null || !root.toUri().toURL().equals(source.getLocation())) return null;
            samePackage &= c.getPackageName().equals(owner.getPackageName());
            chain.add(c.getName());
            Method m;
            try {
                m = c.getDeclaredMethod(parts[1]);
            } catch (NoSuchMethodException absent) {
                continue;
            }
            int flags = m.getModifiers();
            if (m.getReturnType() != void.class || Modifier.isPrivate(flags)
                    || Modifier.isStatic(flags) || Modifier.isAbstract(flags) || m.isSynthetic()
                    || m.isBridge() || (!samePackage && !Modifier.isPublic(flags)
                    && !Modifier.isProtected(flags))) return null;
            return c.getName()+"#"+m.getName()+"()\t"+String.join(",", chain);
        }
        return null;
    }

    public static void main(String[] args) throws Exception {
        Path root = Path.of(args[0]).toRealPath();
        for (String key : Files.readAllLines(Path.of(args[1]))) {
            try {
                String resolved = declaration(root, key);
                if (resolved != null) System.out.println(key+"\t"+resolved);
            } catch (ReflectiveOperationException | LinkageError | SecurityException unavailable) {
                // An unresolved identity is never inferred by name.
            }
        }
    }
}
