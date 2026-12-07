SELECT course_name, COUNT(*) AS enrollment
FROM course_enrollments
GROUP BY course_name;
