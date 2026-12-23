import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

public class PwdGenTest {
    public static void main(String[] args) {
        BCryptPasswordEncoder encoder = new BCryptPasswordEncoder();
        String rawPwd = "123456";
        String hash = encoder.encode(rawPwd);
        System.out.println(hash);
    }
}
